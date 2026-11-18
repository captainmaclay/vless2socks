"""chains_model (MODS_CONTRACT.md "Mod chains (Chains)"): normalize, ids, names, hops and where they may stand, ports,
links from the mod "apps", runtime state and notify."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import chains_model as cm
import mod_host

NODES = [
    {"sid": "Proxy-1", "name": "VLESS DE", "port": 1262, "proto": "vless", "running": True},
    {"sid": "Proxy-2", "name": "VLESS FI", "port": 1263, "proto": "vless", "running": False},
    {"sid": "Proxy-240", "name": "wg-NL-FREE-257", "port": 1310, "proto": "wireguard", "running": True},
    {"sid": "Proxy-5", "name": "AWG", "port": 1320, "proto": "amneziawg", "running": True},
    {"sid": "Proxy-6", "name": "OVPN", "port": 1321, "proto": "openvpn", "running": True},
    {"sid": "Proxy-7", "name": "SOCKS US", "listen": "127.0.0.1:1322", "proto": "socks5", "running": True},
    {"sid": "Proxy-8", "name": "Strange", "port": 1323, "proto": "", "running": True},
]


def apps(watcher=True, auto=True, chain_ids=("chain-1",)):
    return {"version": 1, "watcher": watcher, "counters": {"discord": 1}, "instances": [
        {"id": "app-1", "name": "Приложение1", "auto": auto, "apps": [
            {"sys": "discord1", "exe": "Discord.exe", "name": "Discord",
             "subs": [{"proto": "chain", "proxies": list(chain_ids)},
                      {"proto": "vless", "proxies": ["Proxy-2", "Proxy-1", "Proxy-404"]}]}]}]}


G = cm.hop("group", "discord1.vless")
P1 = cm.hop("proxy", "Proxy-1")
WG = cm.hop("proxy", "Proxy-240")


class NormalizeTest(unittest.TestCase):
    def test_garbage_never_raises(self):
        for raw in (None, 5, "x", [], {"chains": "x"}, {"chains": [1, None, {"hops": 5}]}, {"counter": "zz"}):
            d = cm.normalize(raw)
            self.assertEqual(d["version"], cm.VERSION)
            self.assertIsInstance(d["chains"], list)

    def test_ids_ports_hops_counter(self):
        raw = {"counter": 1, "chains": [
            {"id": "chain-3", "name": "  a   b ", "port": 1903, "hops": [
                {"kind": "proxy", "ref": "Proxy-1"}, {"kind": "group", "ref": "discord1.vless"},
                {"kind": "bad", "ref": "x"}, {"kind": "proxy", "ref": ""}, {"kind": "proxy", "ref": "Proxy-240"}]},
            {"id": "chain-3", "name": "", "port": 1903, "hops": [{"kind": "group", "ref": "discord1.vless"}]},
            {"id": "weird", "name": "x" * 99, "port": 80, "auto": False, "owner": 5}]}
        d = cm.normalize(raw)
        a, b, c = d["chains"]
        self.assertEqual((a["id"], a["name"], a["port"]), ("chain-3", "a b", 1903))
        self.assertEqual([h["ref"] for h in a["hops"]], ["Proxy-1", "Proxy-240"])   # group after hop 1 dropped
        self.assertEqual((b["id"], b["port"], b["hops"][0]["kind"]), ("chain-4", 0, "group"))   # repeated id/port
        self.assertTrue(b["name"].startswith("Цепочка"))
        self.assertEqual((c["id"], len(c["name"]), c["port"], c["auto"], c["owner"]), ("chain-5", 40, 0, False, ""))
        self.assertEqual(d["counter"], 5)
        self.assertEqual(cm.normalize(d), d)

    def test_max_hops(self):
        d = cm.normalize({"chains": [{"id": "chain-1", "hops": [{"kind": "proxy", "ref": f"P{i}"} for i in range(12)]}]})
        self.assertEqual(len(d["chains"][0]["hops"]), cm.MAX_HOPS)

    def test_load_save(self):
        store = {}
        d = cm.empty()
        cm.new_chain(d, [P1, WG], nodes=NODES)
        saved = cm.save(d, set_=store.__setitem__)
        self.assertEqual(store[cm.SETTINGS_KEY], saved)
        self.assertEqual(cm.load(get=lambda k, default=None: store.get(k, default)), saved)
        self.assertEqual(cm.load(get=lambda k, default=None: 1 / 0), cm.empty())


class ChainsTest(unittest.TestCase):
    def test_ids_never_reused(self):
        d = cm.empty()
        a = cm.new_chain(d, [P1])
        b = cm.new_chain(d, [P1])
        self.assertEqual((a["id"], b["id"]), ("chain-1", "chain-2"))
        self.assertTrue(cm.remove_chain(d, "chain-2"))
        self.assertFalse(cm.remove_chain(d, "chain-2"))
        self.assertEqual(cm.new_chain(d)["id"], "chain-3")
        self.assertIs(cm.find(d, "chain-1"), a)
        self.assertIsNone(cm.find(d, "chain-2"))
        self.assertEqual((a["port"], a["auto"], a["owner"]), (0, True, ""))

    def test_auto_names(self):
        d = cm.empty()
        ap = apps()
        c = cm.new_chain(d, [G, WG], owner="discord1", nodes=NODES, apps_data=ap, app_name="Discord")
        self.assertEqual(c["name"], "discord.wireguard")
        self.assertEqual(cm.new_chain(d, [G, WG], nodes=NODES, apps_data=ap, app_name="Discord")["name"],
                         "discord.wireguard 2")
        self.assertEqual(cm.auto_name(d, [G, WG], NODES, ap, app_name="My Discord"), "my-discord.wireguard")
        self.assertEqual(cm.auto_name(d, [P1, WG], NODES), "VLESS DE.wireguard")
        # a group hop 1 names the chain after its application (fix 08.11.2026), not "Discord · VLESS.wireguard"
        self.assertEqual(cm.auto_name(d, [G, WG], NODES, ap), "discord.wireguard 3")
        self.assertEqual(cm.auto_name(d, []), "Цепочка1")
        cm.new_chain(d)
        self.assertEqual(cm.auto_name(d, []), "Цепочка2")
        self.assertEqual(cm.new_chain(d, [P1], name="  мой  ")["name"], "мой")
        self.assertLessEqual(len(cm.auto_name(d, [P1, WG], NODES, app_name="x" * 60)), cm.MAX_NAME_LEN)

    def test_rename(self):
        d = cm.empty()
        c = cm.new_chain(d, [P1])
        self.assertEqual(cm.rename(d, c["id"], "  " + "я" * 50), "я" * 40)
        with self.assertRaises(ValueError):
            cm.rename(d, c["id"], "   ")
        with self.assertRaises(KeyError):
            cm.rename(d, "chain-99", "x")


class HopsTest(unittest.TestCase):
    def test_hop(self):
        self.assertEqual(cm.hop("proxy", " Proxy-1 "), {"kind": "proxy", "ref": "Proxy-1"})
        for bad in (("x", "a"), ("proxy", "")):
            with self.assertRaises(ValueError):
                cm.hop(*bad)

    def test_insert_replace_remove_move(self):
        c = {"hops": [P1]}
        cm.insert_hop(c, 1, WG)
        cm.insert_hop(c, 0, G)
        self.assertEqual([h["ref"] for h in c["hops"]], ["discord1.vless", "Proxy-1", "Proxy-240"])
        cm.replace_hop(c, 1, cm.hop("proxy", "Proxy-7"))
        self.assertEqual(c["hops"][1]["ref"], "Proxy-7")
        self.assertFalse(cm.move_hop(c, 0, 1))              # a group stays hop 1
        self.assertFalse(cm.move_hop(c, 1, -1))
        self.assertTrue(cm.move_hop(c, 1, 1))
        self.assertEqual([h["ref"] for h in c["hops"]], ["discord1.vless", "Proxy-240", "Proxy-7"])
        self.assertFalse(cm.move_hop(c, 2, 1))
        self.assertTrue(cm.remove_hop(c, 0))
        self.assertTrue(cm.remove_hop(c, 0))
        self.assertFalse(cm.remove_hop(c, 0))              # the last hop stays
        self.assertFalse(cm.remove_hop(c, 5))
        full = {"hops": [cm.hop("proxy", f"P{i}") for i in range(cm.MAX_HOPS)]}
        with self.assertRaises(ValueError):
            cm.insert_hop(full, 0, P1)
        with self.assertRaises(IndexError):
            cm.replace_hop({"hops": []}, 0, P1)

    def test_hop_problem(self):
        ap = apps()
        hops = [G, WG]
        p = lambda i, h, nodes=NODES, a=ap: cm.hop_problem(hops, i, h, nodes, a)
        self.assertEqual(p(0, G), "")
        self.assertEqual(p(0, cm.hop("proxy", "Proxy-5")), "")      # AmneziaWG as hop 1: through its local port
        self.assertEqual(p(0, cm.hop("proxy", "Proxy-8")), "")      # any proxy as hop 1
        self.assertIn("только первым", p(1, G))
        self.assertIn("нет такой группы", p(0, cm.hop("group", "discord1.wireguard")))
        self.assertIn("нет такой группы", p(0, cm.hop("group", "zoom1.vless")))
        self.assertIn("нет такой группы", p(0, G, a=None))
        self.assertEqual(p(1, cm.hop("proxy", "Proxy-7")), "")
        self.assertEqual(p(2, cm.hop("proxy", "Proxy-1")), "")      # append a new exit
        self.assertEqual(p(1, cm.hop("proxy", "Proxy-5")), "")      # AmneziaWG hop 2..N: the node hop (08.11.2026)
        self.assertIn("OpenVPN", p(1, cm.hop("proxy", "Proxy-6")))
        self.assertEqual(p(1, cm.hop("proxy", "Proxy-8")), "тип прокси неизвестен")
        self.assertEqual(p(1, cm.hop("proxy", "Proxy-9"), nodes=[]), "тип прокси неизвестен")
        self.assertEqual(p(1, cm.hop("proxy", "Proxy-9")), "нет такого прокси")
        self.assertIn("уже есть", p(2, WG))
        self.assertEqual(p(1, WG), "")                             # the same place: a replacement
        self.assertIn("не больше", p(5, P1))
        self.assertEqual(p(0, {"kind": "x", "ref": "y"}), "неизвестный тип звена")

    def test_can_add(self):
        ap = apps()
        self.assertEqual(cm.can_add({"hops": [P1, WG]}, "left", NODES, ap), (True, ""))
        self.assertEqual(cm.can_add({"hops": []}, "left", NODES, ap), (True, ""))
        ok, why = cm.can_add({"hops": [G, WG]}, "left", NODES, ap)
        self.assertFalse(ok)
        self.assertIn("Discord · VLESS", why)
        self.assertEqual(cm.can_add({"hops": [cm.hop("proxy", "Proxy-5")]}, "left", NODES, ap), (True, ""))
        ok, why = cm.can_add({"hops": [cm.hop("proxy", "Proxy-6")]}, "left", NODES, ap)
        self.assertFalse(ok)
        self.assertIn("OpenVPN", why)
        self.assertEqual(cm.can_add({"hops": [G, WG]}, "right", NODES, ap), (True, ""))
        full = {"hops": [cm.hop("proxy", f"P{i}") for i in range(cm.MAX_HOPS)]}
        self.assertFalse(cm.can_add(full, "right")[0])
        with self.assertRaises(ValueError):
            cm.can_add(full, "up")

    def test_role_title_proto(self):
        self.assertEqual([cm.role(i, 3) for i in range(3)], ["bridge1", "bridge2", "выход"])
        self.assertEqual(cm.role(0, 1), "выход")
        ap = apps()
        self.assertEqual(cm.hop_title(G, NODES, ap), "Discord · VLESS")
        self.assertEqual(cm.hop_title(G, NODES, None), "discord1.vless")
        self.assertEqual(cm.hop_title(WG, NODES), "wg-NL-FREE-257")
        self.assertEqual(cm.hop_title(cm.hop("proxy", "Proxy-77"), NODES), "Proxy-77")
        self.assertEqual(cm.hop_proto(G), "vless")
        self.assertEqual(cm.hop_proto(WG, NODES), "wireguard")
        self.assertEqual(cm.hop_proto(cm.hop("proxy", "Proxy-77"), NODES), "")

    def test_hop1_candidates(self):
        ap = apps()
        self.assertEqual(cm.hop1_candidates({"hops": [G, WG]}, NODES, ap),
                         [("Proxy-2", 1263, False), ("Proxy-1", 1262, True)])    # group order, unknown skipped
        self.assertEqual(cm.hop1_candidates({"hops": [cm.hop("proxy", "Proxy-7")]}, NODES),
                         [("Proxy-7", 1322, True)])                              # port from "listen"
        self.assertEqual(cm.hop1_candidates({"hops": []}, NODES), [])
        self.assertEqual(cm.hop1_candidates({"hops": [G]}, NODES, None), [])


class PortsTest(unittest.TestCase):
    def test_allocate_keeps_and_skips(self):
        d = cm.empty()
        a, b, c = cm.new_chain(d, [P1]), cm.new_chain(d, [P1]), cm.new_chain(d, [P1])
        free = lambda p: p != 1901
        self.assertEqual(cm.allocate_port(d, a["id"], is_free=free), 1900)
        self.assertEqual(cm.allocate_port(d, b["id"], node_ports=[1902, {"port": 1903}], is_free=free), 1904)
        self.assertEqual(cm.allocate_port(d, a["id"], is_free=lambda p: False), 1900)    # given once, kept
        self.assertEqual(cm.ports(d), {"chain-1": 1900, "chain-2": 1904})
        c["port"] = 1900                                                              # clash: another one
        self.assertEqual(cm.allocate_port(d, c["id"], is_free=lambda p: True), 1901)
        with self.assertRaises(RuntimeError):
            cm.allocate_port(d, cm.new_chain(d)["id"], is_free=lambda p: False)
        with self.assertRaises(KeyError):
            cm.allocate_port(d, "chain-99")
        self.assertEqual(cm.http_port(1903), 11903)


class AppsLinksTest(unittest.TestCase):
    def setUp(self):
        self.d = cm.empty()
        cm.new_chain(self.d, [P1, WG], auto=False)      # chain-1, used by Discord
        cm.new_chain(self.d, [P1], auto=True)           # chain-2
        cm.new_chain(self.d, [P1], auto=False)          # chain-3

    def test_users(self):
        self.assertEqual(cm.users(apps(), "chain-1"), ["Приложение1 › Discord"])
        self.assertEqual(cm.users(apps(), "chain-3"), [])
        self.assertEqual(cm.users(None, "chain-1"), [])

    def test_needed(self):
        self.assertEqual(cm.needed(self.d, apps()), ["chain-1", "chain-2"])
        self.assertEqual(cm.needed(self.d, apps(watcher=False)), ["chain-2"])
        self.assertEqual(cm.needed(self.d, apps(auto=False)), ["chain-2"])
        self.assertEqual(cm.needed(self.d, None), ["chain-2"])
        self.assertEqual(cm.needed(self.d, apps(chain_ids=["chain-9"])), ["chain-2"])


class _Node:
    """A live proxy as start_tiers sees it (duck typed): cfg sid, is_bridge_node, chain_bridge."""

    def __init__(self, sid, bridge=False, cb=None):
        self.cfg, self.bridge, self.cb = {"sid": sid}, bridge, cb

    def is_bridge_node(self):
        return self.bridge

    def chain_bridge(self):
        return self.cb


class StartTiersTest(unittest.TestCase):
    """12.11.2026: which nodes the chains kept up need (moved from gui.chain_start_tiers) - Auto-Rotation keeps
    them up (chains_model.needed_nodes), the start brings them up first (tiers)."""

    def data(self):
        return {"version": 1, "counter": 3, "set_counter": 1,
                "sets": [{"id": "set-1", "name": "Fav", "type": "vless", "proxies": ["s-fav"]}],
                "chains": [
                    {"id": "chain-1", "name": "Auto", "auto": True, "port": 1901,
                     "hops": [{"kind": "proxy", "ref": "s-hop1", "pool": ["s-pool"], "sets": ["set-1"]},
                              {"kind": "proxy", "ref": "s-hop2"}]},
                    {"id": "chain-2", "name": "Manual", "auto": False, "port": 1902,
                     "hops": [{"kind": "proxy", "ref": "s-manual"}, {"kind": "proxy", "ref": "s-manual2"}]},
                    {"id": "chain-3", "name": "All", "auto": True, "port": 1903,
                     "hops": [{"kind": "proxy", "ref": "s-hop1", "sets": ["all:vless"]},
                              {"kind": "proxy", "ref": "s-hop2"}]}]}

    def test_tiers_of_needed_chains_only(self):
        nodes = [_Node("s-exit", cb={"chain": "chain-1", "port": 2001}),
                 _Node("s-exit2", cb={"chain": "chain-2", "port": 2002}), _Node("s-plain")]
        self.assertEqual(cm.start_tiers(cm.normalize(self.data()), None, nodes),
                         {"s-hop1": cm.TIER_HOP1, "s-pool": 0, "s-fav": 0, "s-hop2": cm.TIER_HOP,
                          "s-exit": cm.TIER_EXIT})

    def test_apps_chain_counts_when_the_apps_watcher_is_on(self):
        d = cm.empty()
        cm.new_chain(d, [cm.hop("proxy", "Proxy-1"), WG], auto=False)            # chain-1, used by Discord
        self.assertEqual(cm.start_tiers(d, apps(), ()), {"Proxy-1": 0, "Proxy-240": 1})
        self.assertEqual(cm.start_tiers(d, apps(watcher=False), ()), {})

    def test_garbage_gives_nothing(self):
        self.assertEqual(cm.start_tiers("garbage", None, ()), {})
        self.assertEqual(cm.start_tiers(None, None, ()), {})

    def test_needed_nodes_reads_the_settings(self):
        # the lean startup off (on by default since 16.11.2026): every pool / set member is needed
        got = {"chains": self.data(), "apps": None, cm.LEAN_KEY: False}
        with mock.patch("settings_manager.get_setting", side_effect=lambda k, d=None: got.get(k, d)):
            self.assertEqual(cm.needed_nodes([_Node("s-exit", cb={"chain": "chain-3", "port": 2003})]),
                             {"s-hop1", "s-pool", "s-fav", "s-hop2", "s-exit"})
        self.assertEqual(cm.needed_nodes((), data=cm.empty(), apps_data=None), set())


class StateTest(unittest.TestCase):
    def test_state_round_trip_in_the_mod_runtime_dir(self):
        tmp = Path(tempfile.mkdtemp(prefix="v2s_chains_state_"))
        with mock.patch.object(mod_host, "RUNTIME_ROOT", tmp / "runtime" / "mods"):
            self.assertEqual(cm.state_path(), tmp / "runtime" / "mods" / "chains" / "state.json")
            self.assertEqual(cm.load_state(), {})
            state = {"chain-3": {"ok": True, "ping_ms": 412, "ip": "185.184.195.70", "hops": [True, True]}}
            cm.save_state(state)
            self.assertEqual(cm.load_state(), state)
            cm.state_path().write_text("[1]", encoding="utf-8")
            self.assertEqual(cm.load_state(), {})


class NotifyTest(unittest.TestCase):
    def test_host_and_the_other_mod(self):
        sent = []
        cm.notify("chains", send=lambda target, line: sent.append((target, line)))
        self.assertEqual(sent, [("host", "REFRESH"), ("apps", "REFRESH")])
        sent.clear()
        cm.notify("apps", send=lambda target, line: sent.append((target, line)))
        self.assertEqual(sent, [("host", "REFRESH"), ("chains", "REFRESH")])

    def test_failures_are_swallowed(self):
        def boom(target, line):
            raise OSError("down")
        cm.notify("chains", send=boom)

    def test_default_send_uses_the_host_port_and_skips_missing_mod(self):
        import vless2socks.ipc_server as ipc
        with mock.patch.object(ipc, "send_ipc_command", return_value="OK") as host, \
             mock.patch.object(mod_host, "find", return_value=None) as find, \
             mock.patch.object(mod_host, "send_control") as control:
            cm.notify("chains")
        host.assert_called_once_with("REFRESH", port=ipc.DEFAULT_IPC_PORT, timeout=2.0)
        find.assert_called_once_with("apps")
        control.assert_not_called()
        m = mock.Mock(control_port=12345)
        with mock.patch.object(ipc, "send_ipc_command", return_value=None), \
             mock.patch.object(mod_host, "find", return_value=m), \
             mock.patch.object(mod_host, "send_control", return_value="OK") as control:
            cm.notify("apps")
        control.assert_called_once_with(m, "REFRESH")


class Fixes0811Test(unittest.TestCase):
    """08.11.2026: the auto name follows the hops, WireGuard key conflicts, a clear reason for a dead hop 1."""

    def test_retitle_follows_hops_until_renamed(self):
        d = cm.empty()
        c = cm.new_chain(d, [cm.hop("group", "discord1.vless")], nodes=NODES, apps_data=apps())
        self.assertEqual(c["name"], "discord.vless")
        self.assertFalse(c["named"])
        c["hops"] = [P1, WG]
        self.assertTrue(cm.retitle(d, NODES, apps()))
        self.assertEqual(c["name"], "VLESS DE.wireguard")
        self.assertFalse(cm.retitle(d, NODES, apps()))           # stable: its own name is not "taken"
        cm.rename(d, c["id"], "моя")
        c["hops"] = [P1]
        self.assertFalse(cm.retitle(d, NODES, apps()))
        self.assertEqual(c["name"], "моя")
        self.assertTrue(cm.normalize(d)["chains"][0]["named"])

    def test_retitle_needs_nodes_for_proxy_hops(self):
        d = cm.empty()
        c = cm.new_chain(d, [P1, WG], nodes=NODES)
        c["name"] = "old"
        self.assertFalse(cm.retitle(d, [], None))
        self.assertEqual(c["name"], "old")

    def test_owner_names_the_chain(self):
        d = cm.empty()
        c = cm.new_chain(d, [P1, WG], owner="discord1", nodes=NODES, apps_data=apps())
        self.assertEqual(c["name"], "discord.wireguard")

    def test_wg_conflicts(self):
        ap = {"version": 1, "watcher": True, "instances": [{"id": "app-1", "name": "Приложение1", "auto": True,
              "apps": [{"sys": "discord1", "exe": "Discord.exe", "name": "Discord",
                        "subs": [{"proto": "wireguard", "proxies": ["Proxy-240"]}]}]}]}
        chain = {"id": "chain-1", "hops": [P1, WG]}
        (c,) = cm.wg_conflicts(chain, NODES, ap)
        self.assertEqual((c["index"], c["sid"], c["port"], c["running"]), (1, "Proxy-240", 1310, True))
        self.assertEqual(c["apps"], ["Приложение1 › Discord"])
        text = cm.conflict_text(c)
        self.assertIn(":1310", text)
        self.assertIn("Приложение1 › Discord", text)
        stopped = [dict(n, running=False) if n["sid"] == "Proxy-240" else n for n in NODES]
        self.assertEqual(cm.wg_conflicts(chain, stopped, None), [])
        self.assertEqual(cm.wg_conflicts({"hops": [WG, P1]}, NODES, None), [])   # hop 1 IS the node: fine
        self.assertEqual(cm.wg_conflicts({"hops": [P1, cm.hop("proxy", "Proxy-7")]}, NODES, None), [])

    def test_hop1_problem(self):
        self.assertIn("(:1262) запущен, но не пропускает трафик",
                      cm.hop1_problem({"hops": [P1, WG]}, NODES, None, [1262]))
        self.assertIn("(:1263) не запущен", cm.hop1_problem({"hops": [cm.hop("proxy", "Proxy-2"), WG]}, NODES))
        self.assertIn("нет в vless2socks", cm.hop1_problem({"hops": [cm.hop("proxy", "Proxy-404"), WG]}, NODES))
        group = cm.hop1_problem({"hops": [G, WG]}, NODES, apps(), [1262])
        self.assertIn("Discord · VLESS", group)
        self.assertIn(":1262", group)


class ExitNodeTest(unittest.TestCase):
    """MODS_CONTRACT "Exit node": a busy WireGuard exit rides the chain on its own socket."""

    def nodes(self, **over):
        return [dict(n, **over.get(n["sid"], {})) for n in NODES]

    def test_normalize_keeps_mode_and_bridge_port(self):
        d = cm.normalize({"chains": [
            {"id": "chain-1", "hops": [P1, WG], "exit_node": True, "bridge_port": 2003},
            {"id": "chain-2", "hops": [P1, WG], "exit_node": "yes", "bridge_port": 2003},   # repeated port
            {"id": "chain-3", "hops": [P1, WG], "bridge_port": 1999}]})                     # out of range
        a, b, c = d["chains"]
        self.assertEqual((a["exit_node"], a["bridge_port"]), (True, 2003))
        self.assertEqual((b["exit_node"], b["bridge_port"]), (False, 0))
        self.assertEqual(c["bridge_port"], 0)
        self.assertEqual(cm.normalize(d), d)
        new = cm.new_chain(cm.empty(), [P1, WG], nodes=NODES)
        self.assertEqual((new["exit_node"], new["bridge_port"]), (False, 0))

    def test_decide_exit_mode(self):
        chain = {"id": "chain-1", "hops": [P1, WG]}
        self.assertTrue(cm.decide_exit_mode(chain, NODES))                                # its node runs
        free = self.nodes(**{"Proxy-240": {"running": False}})
        self.assertFalse(cm.decide_exit_mode(chain, free))                                # free: dialled by the chain
        ap = {"instances": [{"id": "i", "name": "Приложение1", "apps": [{"sys": "discord1", "name": "Discord",
              "subs": [{"proto": "wireguard", "proxies": ["Proxy-240"]}]}]}]}
        self.assertTrue(cm.decide_exit_mode(chain, free, ap))                             # an application holds it
        riding = self.nodes(**{"Proxy-240": {"running": False, "chain_bridge": {"chain": "chain-1", "port": 2000}}})
        self.assertTrue(cm.decide_exit_mode(chain, riding))                               # it rides this chain
        other = self.nodes(**{"Proxy-240": {"running": False, "chain_bridge": {"chain": "chain-9", "port": 2000}}})
        self.assertFalse(cm.decide_exit_mode(chain, other))
        self.assertFalse(cm.decide_exit_mode({"id": "c", "hops": [P1, cm.hop("proxy", "Proxy-7")]}, NODES))  # socks
        self.assertFalse(cm.decide_exit_mode({"id": "c", "hops": [WG]}, NODES))          # one hop: the node itself
        self.assertFalse(cm.decide_exit_mode({"id": "c", "hops": [WG, P1]}, NODES))      # WG not the exit
        self.assertTrue(cm.decide_exit_mode({"id": "c", "hops": [P1, WG], "exit_node": True}, []))   # unknown: kept
        self.assertFalse(cm.decide_exit_mode({"id": "c", "hops": [P1, WG]}, None))

    def test_refresh_sets_and_clears_the_mode(self):
        d = cm.empty()
        c = cm.new_chain(d, [P1, WG], nodes=NODES)
        self.assertTrue(cm.refresh(d, NODES, None))
        self.assertTrue(c["exit_node"])
        self.assertFalse(cm.refresh(d, NODES, None))
        cm.replace_hop(c, 1, cm.hop("proxy", "Proxy-7"))
        self.assertTrue(cm.refresh(d, NODES, None))
        self.assertFalse(c["exit_node"])
        self.assertEqual(c["name"], "VLESS DE.socks5")                                  # retitle too

    def test_allocate_bridge_port(self):
        d = cm.normalize({"chains": [{"id": "chain-1", "hops": [P1, WG], "bridge_port": 2000},
                                     {"id": "chain-2", "hops": [P1, WG]}]})
        self.assertEqual(cm.allocate_bridge_port(d, "chain-1", lambda p: False), 2000)  # stored one kept
        self.assertEqual(cm.allocate_bridge_port(d, "chain-2", lambda p: p != 2001), 2002)
        self.assertEqual(cm.find(d, "chain-2")["bridge_port"], 2002)
        self.assertEqual(cm.allocate_bridge_port(d, "chain-2", lambda p: False), 2002)  # stable
        with self.assertRaises(RuntimeError):
            cm.allocate_bridge_port(cm.normalize({"chains": [{"id": "chain-1", "hops": [P1]}]}), "chain-1",
                                    lambda p: False)
        with self.assertRaises(KeyError):
            cm.allocate_bridge_port(d, "chain-404")

    def test_hop_problem_a_node_riding_another_chain(self):
        riding = self.nodes(**{"Proxy-240": {"chain_bridge": {"chain": "chain-1", "port": 2000, "name": "A"}}})
        why = cm.hop_problem([P1], 1, WG, riding, None, chain_id="chain-2")
        self.assertEqual(why, "узел уже едет по цепочке A: только bridge1 (вложенная цепочка)")
        self.assertEqual(cm.hop_problem([P1], 1, WG, riding, None), why)                 # unknown chain: refused
        self.assertEqual(cm.hop_problem([P1, WG], 1, WG, riding, None, chain_id="chain-1"), "")   # its own exit
        self.assertEqual(cm.hop_problem([P1], 0, WG, riding, None, chain_id="chain-2"), "")  # bridge1: nested

    def test_wg_conflicts_exit_node_is_not_one(self):
        chain = {"id": "chain-1", "hops": [P1, WG], "exit_node": True}
        self.assertEqual(cm.wg_conflicts(chain, NODES, None), [])
        chain["exit_node"] = False
        self.assertEqual(len(cm.wg_conflicts(chain, NODES, None)), 1)

    def test_node_hop_in_the_middle(self):
        """Variant 2 (08.11.2026): a busy WireGuard hop in the middle is the node hop, not only the exit."""
        S = cm.hop("proxy", "Proxy-7")
        chain = {"id": "chain-1", "hops": [P1, WG, S]}
        self.assertEqual(cm.decide_node_hop(chain, NODES), 1)                             # its node runs
        self.assertFalse(cm.decide_exit_mode(chain, NODES))                               # not the exit
        self.assertEqual(cm.decide_node_hop(chain, self.nodes(**{"Proxy-240": {"running": False}})), 0)
        d = cm.normalize({"chains": [chain]})
        self.assertTrue(cm.refresh(d, NODES))
        c = d["chains"][0]
        self.assertEqual((c["node_hop"], c["exit_node"]), (1, True))
        self.assertEqual(cm.node_port(c, NODES), 1310)
        self.assertEqual(cm.wg_conflicts(c, NODES), [])                                   # the node IS that hop
        self.assertFalse(cm.refresh(d, NODES))                                            # stable
        self.assertEqual(cm.normalize(d), d)
        free = self.nodes(**{"Proxy-240": {"running": False}})
        self.assertTrue(cm.refresh(d, free))
        self.assertEqual((c["node_hop"], c["exit_node"]), (0, False))

    def test_node_hop_normalize(self):
        d = cm.normalize({"chains": [
            {"id": "chain-1", "hops": [P1, WG], "exit_node": True},                      # the first version
            {"id": "chain-2", "hops": [P1, WG, cm.hop("proxy", "Proxy-7")], "node_hop": 1},
            {"id": "chain-3", "hops": [P1, WG], "node_hop": 5},                          # out of range
            {"id": "chain-4", "hops": [P1, WG], "node_hop": 0, "exit_node": False}]})
        self.assertEqual([(c["node_hop"], c["exit_node"]) for c in d["chains"]],
                         [(1, True), (1, True), (0, False), (0, False)])
        self.assertEqual(cm.new_chain(cm.empty(), [P1, WG], nodes=NODES)["node_hop"], 0)

    def test_second_busy_wg_hop_stays_a_conflict(self):
        wg2 = dict(NODES[2], sid="Proxy-241", name="wg-NL-FREE-48", port=1311)
        nodes = NODES + [wg2]
        chain = {"id": "chain-1", "hops": [P1, WG, cm.hop("proxy", "Proxy-241")]}
        self.assertEqual(cm.decide_node_hop(chain, nodes), 1)                             # the first one
        chain["node_hop"] = 1
        self.assertEqual([c["index"] for c in cm.wg_conflicts(chain, nodes)], [2])

    def test_nested_of(self):
        d = cm.empty()
        a = cm.new_chain(d, [cm.hop("proxy", "Proxy-2"), WG], name="A", nodes=NODES)
        riding = self.nodes(**{"Proxy-240": {"chain_bridge": {"chain": a["id"], "port": 2000, "name": "A"}}})
        self.assertEqual(cm.nested_of(WG, riding, d, None), (a["id"], "A", "VLESS FI → wg-NL-FREE-257"))
        self.assertIsNone(cm.nested_of(WG, riding, d, None, own=a["id"]))               # A's own exit
        self.assertIsNone(cm.nested_of(P1, riding, d, None))
        gone = self.nodes(**{"Proxy-240": {"chain_bridge": {"chain": "chain-9", "port": 2000, "name": "B"}}})
        self.assertEqual(cm.nested_of(WG, gone, d, None), ("chain-9", "B", ""))         # unknown chain: host's name
        ap = {"instances": [{"id": "i", "name": "П", "apps": [{"sys": "discord1", "name": "Discord",
              "subs": [{"proto": "wireguard", "proxies": ["Proxy-240"]}]}]}]}
        self.assertEqual(cm.nested_of(cm.hop("group", "discord1.wireguard"), riding, d, ap)[0], a["id"])
        self.assertEqual(cm.exit_port(a, NODES), 0)                                       # no node hop
        a["node_hop"] = 1
        self.assertEqual(cm.exit_port(a, NODES), 1310)


class AutoPickModelTest(unittest.TestCase):
    """Hop auto-pick (08.11.2026): "auto" + "pool" on a proxy hop."""

    def test_normalize_keeps_auto_and_pool_only_when_set(self):
        d = cm.normalize({"chains": [{"id": "chain-1", "hops": [
            {"kind": "proxy", "ref": "Proxy-1", "auto": True, "pool": ["Proxy-1", "Proxy-2", "Proxy-2", "", 5]},
            {"kind": "proxy", "ref": "Proxy-240"},
            {"kind": "proxy", "ref": "Proxy-7", "auto": "yes", "pool": []}]}]})
        h = d["chains"][0]["hops"]
        self.assertEqual(h[0], {"kind": "proxy", "ref": "Proxy-1", "auto": True, "pool": ["Proxy-1", "Proxy-2"]})
        self.assertEqual(h[1], {"kind": "proxy", "ref": "Proxy-240"})              # a plain hop stays plain
        self.assertEqual(h[2], {"kind": "proxy", "ref": "Proxy-7"})
        self.assertTrue(cm.hop_auto(h[0]))
        self.assertFalse(cm.hop_auto(h[1]))
        self.assertEqual(cm.normalize(d), d)

    def test_set_hop_auto(self):
        chain = {"id": "chain-1", "hops": [G, cm.hop("proxy", "Proxy-2")]}
        with self.assertRaises(ValueError):
            cm.set_hop_auto(chain, 0, True, ["Proxy-1"])                           # a group: its own order
        h = cm.set_hop_auto(chain, 1, True, ["Proxy-7", "Proxy-1"])
        self.assertEqual(h["pool"], ["Proxy-2", "Proxy-7", "Proxy-1"])             # the current one kept, first
        self.assertTrue(cm.hop_auto(h))
        cm.set_hop_auto(chain, 1, False, [])
        self.assertEqual(chain["hops"][1], {"kind": "proxy", "ref": "Proxy-2"})
        with self.assertRaises(IndexError):
            cm.set_hop_auto(chain, 5, True)

    def test_pool_candidates_reasons(self):
        chain = {"id": "chain-1", "hops": [P1, cm.hop("proxy", "Proxy-2")]}
        sids = ["Proxy-2", "Proxy-240", "Proxy-5", "Proxy-7", "Proxy-404", "Proxy-1"]
        why = {c["sid"]: c["why"] for c in cm.pool_candidates(chain, 1, sids, NODES)}
        self.assertEqual(why["Proxy-2"], "")                                         # its own proxy
        self.assertIn("ключ WireGuard занят", why["Proxy-240"])                      # a running WG node
        self.assertIn("автоподбором не берётся", why["Proxy-5"])                     # AmneziaWG: only the node hop
        self.assertEqual(why["Proxy-7"], "")
        self.assertEqual(why["Proxy-404"], "нет в vless2socks")
        self.assertIn("уже есть", why["Proxy-1"])                                    # it is hop 1 already
        free = [dict(n, running=False) if n["sid"] == "Proxy-240" else n for n in NODES]
        self.assertEqual({c["sid"]: c["why"] for c in cm.pool_candidates(chain, 1, ["Proxy-240"], free)},
                         {"Proxy-240": ""})                                          # a free WG key: may be picked
        first = {c["sid"]: c for c in cm.pool_candidates(chain, 0, ["Proxy-5", "Proxy-2"], NODES)}
        self.assertEqual(first["Proxy-5"]["why"], "")                                # hop 1: any proto (local port)
        self.assertEqual((first["Proxy-5"]["port"], first["Proxy-5"]["running"]), (1320, True))


BRIDGED = [dict(n, bridge=n["sid"] in ("Proxy-1", "Proxy-2", "Proxy-7")) for n in NODES]


class OnBridgeModelTest(unittest.TestCase):
    """On-Bridge via chains (stage 2, 08.11.2026): the service chain of a node."""

    def test_make_onbridge_chain(self):
        d = cm.empty()
        cm.new_chain(d, [P1, WG], nodes=NODES)                                     # an ordinary chain-1
        c = cm.make_onbridge_chain(d, "Proxy-240", BRIDGED)
        self.assertEqual((c["id"], c["name"], c["named"], c["auto"], c["owner"]),
                         ("chain-2", "On-Bridge · wg-NL-FREE-257", True, True, ""))
        self.assertEqual((c["service"], c["node"], c["node_hop"], c["exit_node"]), ("on_bridge", "Proxy-240", 1, True))
        self.assertEqual(c["hops"][0], {"kind": "proxy", "ref": "Proxy-1", "auto": True,
                                        "pool": ["Proxy-1", "Proxy-2", "Proxy-7"], "pool_source": "bridge",
                                        "pool_exclude": [], "pref": ""})
        self.assertEqual(c["hops"][1], {"kind": "proxy", "ref": "Proxy-240"})
        self.assertIs(cm.make_onbridge_chain(d, "Proxy-240", BRIDGED), c)          # one per node
        self.assertIs(cm.onbridge_chain(d, "Proxy-240"), c)
        self.assertIsNone(cm.onbridge_chain(d, "Proxy-1"))
        self.assertTrue(cm.is_service(c))
        self.assertFalse(cm.is_service(d["chains"][0]))
        # normalize keeps it; an ordinary chain gets no service keys
        n = cm.normalize(json.loads(json.dumps(d)))
        self.assertEqual(n["chains"][1], c)
        self.assertNotIn("service", n["chains"][0])
        self.assertNotIn("node", n["chains"][0])
        self.assertEqual(cm.normalize(n), n)

    def test_pref_exclude_and_errors(self):
        d = cm.empty()
        c = cm.make_onbridge_chain(d, "Proxy-1", BRIDGED, pref="Proxy-7", exclude=["Proxy-2", "Proxy-7"])
        self.assertEqual(c["hops"][0]["ref"], "Proxy-7")                           # pref first, never excluded
        self.assertEqual(c["hops"][0]["pool"], ["Proxy-7"])                        # the node itself is not a bridge
        self.assertEqual(c["hops"][0]["pool_exclude"], ["Proxy-2"])
        awg = cm.make_onbridge_chain(cm.empty(), "Proxy-5", BRIDGED)                 # AmneziaWG rides it (mihomo)
        self.assertEqual(awg["hops"][1]["ref"], "Proxy-5")
        with self.assertRaisesRegex(ValueError, "OpenVPN"):
            cm.make_onbridge_chain(d, "Proxy-6", BRIDGED)
        with self.assertRaisesRegex(ValueError, "нет мостов: отметьте прокси флагом 🌉 Bridge"):
            cm.make_onbridge_chain(d, "Proxy-240", NODES)
        c2 = cm.make_onbridge_chain(d, "Proxy-240", BRIDGED, pref="Proxy-8")       # pref is no bridge: waits
        self.assertEqual(c2["hops"][0]["ref"], "Proxy-1")
        self.assertEqual(len(d["chains"]), 2)

    def test_effective_pool_is_dynamic(self):
        h = {"kind": "proxy", "ref": "Proxy-2", "auto": True, "pool": ["Proxy-2"], "pool_source": "bridge",
             "pool_exclude": ["Proxy-1"], "pref": "Proxy-7"}
        self.assertEqual(cm.bridge_sids(BRIDGED), ["Proxy-1", "Proxy-2", "Proxy-7"])
        self.assertEqual(cm.effective_pool(h, BRIDGED), ["Proxy-7", "Proxy-2"])
        self.assertEqual(cm.effective_pool(h, BRIDGED, own="Proxy-2"), ["Proxy-7"])
        more = BRIDGED + [{"sid": "Proxy-9", "port": 1400, "proto": "vless", "bridge": True}]
        self.assertEqual(cm.effective_pool(h, more), ["Proxy-7", "Proxy-2", "Proxy-9"])     # a new bridge joins
        off = [dict(n, bridge=False) if n["sid"] == "Proxy-7" else n for n in BRIDGED]
        self.assertEqual(cm.effective_pool(h, off), ["Proxy-2"])                   # the flag taken off: out
        self.assertEqual(cm.effective_pool(h, []), ["Proxy-2"])                    # unknown nodes: the stored one
        self.assertEqual(cm.effective_pool({"pool": ["Proxy-1", "Proxy-8"]}, BRIDGED), ["Proxy-1", "Proxy-8"])
        self.assertTrue(cm.hop_auto(dict(h, pool=[])))                             # dynamic: auto without a pool
        chain = {"id": "chain-1", "service": "on_bridge", "node": "Proxy-240",
                 "hops": [h, cm.hop("proxy", "Proxy-240")]}
        cands = cm.pool_candidates(chain, 0, nodes=more)
        self.assertEqual([(c["sid"], c["why"]) for c in cands],
                         [("Proxy-7", ""), ("Proxy-2", ""), ("Proxy-9", "")])

    def test_set_and_remove(self):
        d = cm.empty()
        cm.make_onbridge_chain(d, "Proxy-240", BRIDGED)
        c = cm.set_onbridge_pool(d, "Proxy-240", pref="Proxy-7", exclude=["Proxy-1"])
        self.assertEqual((c["hops"][0]["ref"], c["hops"][0]["pref"], c["hops"][0]["pool_exclude"]),
                         ("Proxy-7", "Proxy-7", ["Proxy-1"]))
        self.assertEqual(c["hops"][0]["pool"], ["Proxy-7", "Proxy-2"])
        c = cm.set_onbridge_pool(d, "Proxy-240", pref="", exclude=["Proxy-7"])
        self.assertEqual((c["hops"][0]["ref"], c["hops"][0]["pref"]), ("Proxy-2", ""))   # excluded: gives way
        with self.assertRaises(KeyError):
            cm.set_onbridge_pool(d, "Proxy-1")
        self.assertFalse(cm.remove_onbridge_chain(d, "Proxy-1"))
        self.assertTrue(cm.remove_onbridge_chain(d, "Proxy-240"))
        self.assertEqual(d["chains"], [])

    def test_node_hop_and_locked_hops(self):
        d = cm.empty()
        c = cm.make_onbridge_chain(d, "Proxy-2", BRIDGED)                         # a stopped VLESS node
        c["node_hop"] = 0
        self.assertEqual(cm.decide_node_hop(c, BRIDGED), 1)                        # always the node
        self.assertEqual(cm.decide_node_hop(c), 1)
        self.assertFalse(cm.refresh(dict(d), []))
        cm.refresh(d, BRIDGED)
        self.assertEqual((c["node_hop"], c["exit_node"]), (1, True))
        hops = c["hops"]
        locked = "служебная цепочка On-Bridge: меняется из Обзора"
        self.assertEqual(cm.hop_problem(hops, 1, cm.hop("proxy", "Proxy-7"), BRIDGED), locked)
        self.assertEqual(cm.hop_problem(hops, 2, cm.hop("proxy", "Proxy-7"), BRIDGED), locked)
        self.assertEqual(cm.hop_problem(hops, 1, hops[1], BRIDGED, chain_id=c["id"]), "")   # as it is: fine
        self.assertEqual(cm.hop_problem(hops, 0, cm.hop("proxy", "Proxy-7"), BRIDGED), "")  # another bridge
        self.assertIn("только мост", cm.hop_problem(hops, 0, cm.hop("proxy", "Proxy-240"), BRIDGED))
        self.assertEqual(cm.can_add(c, "right", BRIDGED), (False, locked))
        self.assertEqual(cm.can_add(c, "left", BRIDGED), (False, locked))
        cm.replace_hop(c, 0, cm.hop("proxy", "Proxy-7"))                         # the bridge keeps its pool keys
        self.assertEqual((hops[0]["ref"], hops[0]["pool_source"]), ("Proxy-7", "bridge"))
        self.assertEqual(cm.wg_conflicts(c, BRIDGED), [])


class GeoBlockTest(unittest.TestCase):
    """SystemProfile chains never through Russian / Belarusian IPs (08.11.2026)."""

    def nodes(self):
        out = [dict(n, country="Germany", flag="🇩🇪") for n in NODES]
        out[1] = dict(out[1], country="Russia", flag="🇷🇺")                     # Proxy-2 - a Russian bridge
        out[5] = dict(out[5], system_proxy=True, country="United States", flag="🇺🇸")   # Proxy-7 - SP node
        return out

    def test_rule(self):
        n = self.nodes()
        sp = {"id": "chain-1", "hops": [cm.hop("proxy", "Proxy-2"), cm.hop("proxy", "Proxy-7")]}
        plain = {"id": "chain-2", "hops": [cm.hop("proxy", "Proxy-2"), cm.hop("proxy", "Proxy-240")]}
        self.assertTrue(cm.sp_chain(sp, n))
        self.assertFalse(cm.sp_chain(plain, n))
        self.assertIn("Russia", cm.geo_problem(sp, "Proxy-2", n, on=True))
        self.assertEqual(cm.geo_problem(sp, "Proxy-7", n, on=True), "")               # the SP node itself
        self.assertEqual(cm.geo_problem(sp, "Proxy-1", n, on=True), "")
        self.assertEqual(cm.geo_problem(plain, "Proxy-2", n, on=True), "")            # not a SystemProfile chain
        self.assertEqual(cm.geo_problem(sp, "Proxy-2", n, on=False), "")              # the setting off
        self.assertEqual(cm.geo_blocked_hops(sp, n, on=True)[0][0], 0)
        by = [dict(x, country="Belarus", flag="🇧🇾") if x["sid"] == "Proxy-1" else x for x in n]
        self.assertIn("Belarus", cm.geo_problem(sp, "Proxy-1", by, on=True))
        unknown = [dict(x, country="", flag="") if x["sid"] == "Proxy-1" else x for x in n]
        self.assertIn("не проверена", cm.geo_problem(sp, "Proxy-1", unknown, on=True))

    def test_pool_and_hop1_candidates_skip_forbidden(self):
        n = self.nodes()
        sp = {"id": "chain-1", "hops": [{"kind": "proxy", "ref": "Proxy-1", "auto": True,
                                         "pool": ["Proxy-1", "Proxy-2"]}, cm.hop("proxy", "Proxy-7")]}
        with mock.patch.object(cm, "geo_block_on", return_value=True):
            why = {c["sid"]: c["why"] for c in cm.pool_candidates(sp, 0, nodes=n)}
            self.assertEqual(why["Proxy-1"], "")
            self.assertIn("Russia", why["Proxy-2"])
            sp["hops"][0]["ref"] = "Proxy-2"
            self.assertEqual(cm.hop1_candidates(sp, n), [])                              # the Russian bridge
        with mock.patch.object(cm, "geo_block_on", return_value=False):
            self.assertEqual([c[0] for c in cm.hop1_candidates(sp, n)], ["Proxy-2"])

    def test_setting_default_on(self):
        self.assertTrue(cm.geo_block_on(lambda key, default=None: default))
        self.assertFalse(cm.geo_block_on(lambda key, default=None: False))


class AmneziaNodeHopTest(unittest.TestCase):
    """08.11.2026: AmneziaWG hop 2..N - always the node hop: its own mihomo dials through the chain's bridge port."""

    def test_awg_is_the_node_hop(self):
        chain = {"id": "chain-1", "hops": [P1, cm.hop("proxy", "Proxy-5"), cm.hop("proxy", "Proxy-7")]}
        self.assertEqual(cm.decide_node_hop(chain, NODES), 1)
        stopped = [dict(n, running=False) for n in NODES]
        self.assertEqual(cm.decide_node_hop(chain, stopped), 1)                     # running or not
        chain["hops"].append(cm.hop("proxy", "Proxy-240"))                          # + a busy WG: AWG keeps it
        self.assertEqual(cm.decide_node_hop(chain, NODES), 1)
        self.assertEqual(cm.decide_node_hop({"id": "c", "hops": [cm.hop("proxy", "Proxy-5"), P1]}, NODES), 0)

    def test_one_awg_node_hop_per_chain(self):
        nodes = NODES + [{"sid": "Proxy-55", "name": "AWG2", "port": 1355, "proto": "amneziawg"}]
        hops = [P1, cm.hop("proxy", "Proxy-5")]
        self.assertIn("уже есть звено-узел AWG", cm.hop_problem(hops, 2, cm.hop("proxy", "Proxy-55"), nodes))
        self.assertEqual(cm.hop_problem(hops, 1, cm.hop("proxy", "Proxy-55"), nodes), "")   # a replacement
        self.assertEqual(cm.hop_problem(hops, 0, cm.hop("proxy", "Proxy-55"), nodes), "")   # hop 1: own port
        ok, why = cm.can_add({"hops": [cm.hop("proxy", "Proxy-55"), P1, cm.hop("proxy", "Proxy-5")]}, "left", nodes)
        self.assertFalse(ok)
        self.assertIn("звено-узел AmneziaWG", why)



class HopIdTypeLockSetTest(unittest.TestCase):
    """Hop service id, type, 🔒 lock and user sets (decision of the user 09.11.2026)."""

    NODES2 = NODES + [{"sid": "Proxy-3", "name": "VLESS NL", "port": 1264, "proto": "vless", "running": True},
                      {"sid": "Proxy-241", "name": "wg-2", "port": 1311, "proto": "wireguard", "running": False}]

    def chain(self, d, hops=None):
        return cm.new_chain(d, [dict(h) for h in (hops or [P1, cm.hop("proxy", "Proxy-2")])], nodes=self.NODES2)

    def test_hop_id_given_on_demand_never_reused(self):
        d = cm.empty()
        c = self.chain(d)
        self.assertNotIn("id", c["hops"][0])                       # not given until asked
        self.assertEqual(cm.ensure_hop_id(d, c, 1), "hop-1")
        self.assertEqual(cm.ensure_hop_id(d, c, 1), "hop-1")       # stable
        self.assertEqual(cm.ensure_hop_id(d, c, 0), "hop-2")
        cm.remove_hop(c, 1)
        c2 = self.chain(d)
        self.assertEqual(cm.ensure_hop_id(d, c2, 0), "hop-3")      # never reused
        d = cm.normalize(d)
        self.assertEqual(d["hop_counter"], 3)
        self.assertEqual(cm.find_hop(d, "hop-3")[1], 0)

    def test_normalize_drops_a_repeated_hop_id_and_keeps_old_data_as_it_was(self):
        raw = {"chains": [{"id": "chain-1", "hops": [{"kind": "proxy", "ref": "Proxy-1", "id": "hop-4"},
                                                     {"kind": "proxy", "ref": "Proxy-2", "id": "hop-4"}]}]}
        d = cm.normalize(raw)
        self.assertEqual(d["chains"][0]["hops"][0]["id"], "hop-4")
        self.assertNotIn("id", d["chains"][0]["hops"][1])
        self.assertEqual(d["hop_counter"], 4)
        plain = cm.normalize({"chains": [{"id": "chain-1", "hops": [P1]}]})
        self.assertNotIn("hop_counter", plain)
        self.assertNotIn("sets", plain)

    def test_replace_keeps_id_lock_and_set_of_the_place(self):
        d = cm.empty()
        c = self.chain(d)
        cm.ensure_hop_id(d, c, 1)
        st = cm.new_set(d, "Быстрые", "vless", ["Proxy-2", "Proxy-3"])
        cm.bind_set(d, c, 1, st["id"], self.NODES2)
        cm.set_hop_lock(c, 1, True)
        cm.replace_hop(c, 1, cm.hop("proxy", "Proxy-3"))
        h = c["hops"][1]
        self.assertEqual((h["id"], h["lock"], h["set"], h["ref"]), ("hop-1", True, st["id"], "Proxy-3"))
        cm.sync_sets(d, self.NODES2)
        self.assertEqual(h["pool"], ["Proxy-3", "Proxy-2"])

    def test_lock_turns_auto_pick_off_and_keeps_the_pool(self):
        c = self.chain(cm.empty())
        cm.set_hop_auto(c, 1, True, ["Proxy-3"])
        self.assertTrue(cm.hop_auto(c["hops"][1]))
        cm.set_hop_lock(c, 1, True)
        self.assertFalse(cm.hop_auto(c["hops"][1]))
        self.assertEqual(c["hops"][1]["pool"], ["Proxy-2", "Proxy-3"])
        cm.set_hop_lock(c, 1, False)
        self.assertTrue(cm.hop_auto(c["hops"][1]))
        with self.assertRaises(ValueError):
            cm.set_hop_lock(cm.new_chain(cm.empty(), [G]), 0, True)

    def test_lock_reason_of_node_hop_group_and_service(self):
        d = cm.empty()
        c = cm.new_chain(d, [G, WG], nodes=self.NODES2)
        cm.refresh(d, self.NODES2, apps())
        self.assertIn("группа", cm.lock_reason(c, 0))
        self.assertIn("звено-узел", cm.lock_reason(c, 1))           # the running WireGuard node is the hop
        self.assertEqual(cm.lock_reason(self.chain(cm.empty()), 1), "")

    def test_sets_normalize_bind_and_type(self):
        d = cm.empty()
        st = cm.new_set(d, "", "vless", ["Proxy-3", "Proxy-3", "Proxy-240"])
        self.assertEqual((st["id"], st["name"], st["proxies"]), ("set-1", "Набор VLESS", ["Proxy-3", "Proxy-240"]))
        c = self.chain(d)
        h = cm.bind_set(d, c, 1, st["id"], self.NODES2)
        self.assertEqual(h["pool"], ["Proxy-2", "Proxy-3"])          # the current first, a WireGuard one dropped
        self.assertTrue(cm.hop_auto(h))
        self.assertEqual(h["type"], "vless")
        wg = cm.new_set(d, "WG", "wireguard", ["Proxy-241"])
        with self.assertRaises(ValueError):
            cm.bind_set(d, c, 1, wg["id"], self.NODES2)               # a set of another type
        d2 = cm.normalize(d)
        self.assertEqual([s["id"] for s in d2["sets"]], ["set-1", "set-2"])
        self.assertEqual(d2["chains"][0]["hops"][1]["set"], "set-1")
        self.assertEqual(cm.sets_for(d2, "vless")[0]["id"], "all:vless")   # the built-in set first
        self.assertEqual([s["id"] for s in cm.sets_for(d2, "vless")[1:]], ["set-1"])

    def test_builtin_set_follows_the_node_list(self):
        d = cm.empty()
        c = self.chain(d)
        cm.bind_set(d, c, 1, "all:vless", self.NODES2)
        self.assertEqual(c["hops"][1]["pool"], ["Proxy-2", "Proxy-1", "Proxy-3"])
        nodes = self.NODES2 + [{"sid": "Proxy-9", "name": "new", "port": 1290, "proto": "vless"}]
        self.assertTrue(cm.refresh(d, nodes))
        self.assertIn("Proxy-9", c["hops"][1]["pool"])
        self.assertFalse(cm.sync_sets(d, nodes))                     # nothing new: no store

    def test_remove_set_keeps_the_last_pool_and_unbinds(self):
        d = cm.empty()
        st = cm.new_set(d, "A", "vless", ["Proxy-3"])
        c = self.chain(d)
        cm.bind_set(d, c, 1, st["id"], self.NODES2)
        self.assertEqual(cm.remove_set(d, st["id"]), 1)
        self.assertNotIn("set", c["hops"][1])
        self.assertEqual(c["hops"][1]["pool"], ["Proxy-2", "Proxy-3"])
        d = cm.normalize({"chains": [{"id": "chain-1", "hops": [P1, {"kind": "proxy", "ref": "Proxy-2",
                                                                       "set": "set-9"}]}]})
        self.assertNotIn("set", d["chains"][0]["hops"][1])          # an unknown set is dropped

    def test_set_hop_type_needs_a_proxy_of_that_type(self):
        d = cm.empty()
        c = self.chain(d)
        with self.assertRaises(ValueError):
            cm.set_hop_type(c, 1, "wireguard", nodes=self.NODES2)     # the current proxy is VLESS
        h = cm.set_hop_type(c, 1, "wireguard", "Proxy-241", self.NODES2)
        self.assertEqual((h["ref"], h["type"]), ("Proxy-241", "wireguard"))
        self.assertIn("своём процессе", cm.type_problem(c, 1, "openvpn"))
        self.assertEqual(cm.type_problem(c, 0, "openvpn"), "")
        self.assertEqual(cm.type_problem(c, 1, "amneziawg"), "")     # the node hop

    def test_pool_candidates_gray_another_type(self):
        d = cm.empty()
        c = self.chain(d)
        cm.set_hop_type(c, 1, "vless", nodes=self.NODES2)
        why = {x["sid"]: x["why"] for x in cm.pool_candidates(c, 1, ["Proxy-3", "Proxy-7"], self.NODES2)}
        self.assertEqual(why["Proxy-3"], "")
        self.assertIn("тип звена VLESS", why["Proxy-7"])



class ServiceChainForAppsTest(unittest.TestCase):
    """09.11.2026: applications never use a service On-Bridge chain itself - its CLONE, whose node hop goes through
    the node's own socket (the node keeps riding its service chain: one route, one key, no race)."""

    def setUp(self):
        self.d = cm.empty()
        self.bridged = [dict(n, bridge=n["sid"] == "Proxy-1") for n in NODES]
        self.wg = cm.make_onbridge_chain(self.d, "Proxy-240", self.bridged)

    def test_clone_of_a_service_chain(self):
        d, wg = self.d, self.wg
        self.assertEqual(cm.app_chain_problem(d, None, wg["id"], "discord1", NODES), "")
        self.assertEqual(cm.app_chain_problem(d, None, "chain-99", "discord1", NODES), "нет такой цепочки")
        cl = cm.clone_chain(d, wg["id"], self.bridged, owner="discord1")
        self.assertFalse(cm.is_service(cl))
        self.assertEqual((cl["clone_of"], cl["owner"], cl["auto"]), (wg["id"], "discord1", True))
        self.assertIn("копия", cl["name"])
        h1, h2 = cl["hops"]
        self.assertEqual((h1["ref"], h1["auto"]), ("Proxy-1", True))
        self.assertNotIn("pool_source", h1)                       # an own pool now
        self.assertEqual(h2, {"kind": "proxy", "ref": "Proxy-240", "socket": True})
        self.assertIs(cm.clone_of(d, wg["id"], "discord1"), cl)
        self.assertIsNone(cm.clone_of(d, wg["id"], "telegram1"))
        d2 = cm.normalize(d)                                      # the keys survive a save
        c2 = cm.find(d2, cl["id"])
        self.assertEqual(c2["clone_of"], wg["id"])
        self.assertTrue(c2["hops"][1]["socket"])
        # the running WireGuard node is NOT the node hop of the clone (it rides its service chain), no conflict
        nodes = [dict(n, chain_bridge={"chain": wg["id"], "port": 2000, "name": wg["name"]})
                 if n["sid"] == "Proxy-240" else n for n in NODES]
        nodes = [dict(n, running=True) if n["sid"] == "Proxy-240" else n for n in nodes]
        self.assertEqual(cm.decide_node_hop(cl, nodes), 0)
        self.assertEqual(cm.wg_conflicts(cl, nodes), [])
        self.assertEqual(cm.hop_problem(cl["hops"], 1, cl["hops"][1], nodes, chain_id=cl["id"]), "")
        self.assertEqual(cm.socket_port(cl["hops"][1], nodes), 1310)
        self.assertEqual(cm.socket_port(cl["hops"][1], [dict(n, running=False) for n in nodes]), 0)

    def test_socket_hop_pool_takes_wg_amnezia_and_others(self):
        d = cm.empty()
        c = cm.new_chain(d, [P1, cm.hop("proxy", "Proxy-2")], nodes=NODES)
        cm.set_hop_socket(c, 1, True)
        nodes = NODES + [{"sid": "Proxy-9", "name": "AWG off", "port": 1330, "proto": "amneziawg",
                          "running": False}]
        why = {x["sid"]: x["why"] for x in cm.pool_candidates(
            c, 1, ["Proxy-240", "Proxy-5", "Proxy-7", "Proxy-6", "Proxy-9"], nodes)}
        self.assertEqual(why["Proxy-240"], "")                    # a running WireGuard node: its socket
        self.assertEqual(why["Proxy-5"], "")                      # a running AmneziaWG node: its socket
        self.assertEqual(why["Proxy-7"], "")                      # SOCKS5
        self.assertEqual(why["Proxy-6"], "")                      # a running OpenVPN node: its socket
        self.assertIn("только запущенный узел", why["Proxy-9"])
        with self.assertRaises(ValueError):
            cm.set_hop_socket(c, 0, True)
        cm.set_hop_socket(c, 1, False)
        self.assertNotIn("socket", c["hops"][1])
        self.assertIn("узел-звено", {x["sid"]: x["why"] for x in cm.pool_candidates(c, 1, ["Proxy-5"], NODES)}[
            "Proxy-5"])                                           # without the socket: as before

    def test_holders(self):
        d, wg = self.d, self.wg
        plain = cm.new_chain(d, [P1, WG], nodes=NODES)
        a = apps(chain_ids=(wg["id"],))
        self.assertEqual(cm.app_users(a, wg["id"]), [("discord1", "Приложение1 › Discord")])
        self.assertIn("Приложение1 › Discord", cm.chain_holders(d, a, wg["id"], NODES, own_app="telegram1"))
        nodes = [dict(n, chain_bridge={"chain": wg["id"], "port": 2000, "name": wg["name"]})
                 if n["sid"] == "Proxy-1" else n for n in NODES]
        self.assertIn(f"цепочка {plain['name']}", cm.chain_holders(d, None, wg["id"], nodes))
        self.assertTrue(cm.service_for_apps(wg, NODES))
        self.assertFalse(cm.service_for_apps(plain, NODES))


class FastReserveModelTest(unittest.TestCase):
    """Fastest favorites with reserved exits (decision of the user 09.11.2026): multi-type sets ("Избранное"),
    fast / reserve hops, reserve_problem, reserved_sids, nodes_to_stop, pool_candidates of a reserved hop."""

    NODES3 = NODES + [{"sid": "Proxy-241", "name": "wg-2", "port": 1311, "proto": "wireguard", "running": False},
                      {"sid": "Proxy-242", "name": "wg-sp", "port": 1312, "proto": "wireguard", "running": False,
                       "system_proxy": True},
                      {"sid": "Proxy-243", "name": "wg-ob", "port": 1313, "proto": "wireguard", "running": False,
                       "onbridge_chain": "chain-9"},
                      {"sid": "Proxy-244", "name": "wg-tg", "port": 1314, "proto": "wireguard", "running": False,
                       "telegram_proxy": True},
                      {"sid": "Proxy-3", "name": "VLESS NL", "port": 1264, "proto": "vless", "running": True}]

    def reserve_chain(self, d, pool=("Proxy-240", "Proxy-241", "Proxy-5")):
        c = cm.new_chain(d, [dict(P1), dict(WG)], nodes=self.NODES3)
        cm.set_hop_reserve(c, 1, True, self.NODES3)
        c["hops"][1]["pool"] = list(pool)
        return c

    def test_multi_type_set_normalize_and_old_type(self):
        d = cm.normalize({"sets": [{"id": "set-1", "name": "Discord WG", "types": ["wireguard", "amneziawg", "x"]},
                                   {"id": "set-2", "name": "old", "type": "vless", "proxies": ["Proxy-1"]},
                                   {"id": "set-3", "types": ["bad"]}]})
        self.assertEqual([(s["id"], s["type"], s["types"]) for s in d["sets"]],
                         [("set-1", "wireguard", ["wireguard", "amneziawg"]), ("set-2", "vless", ["vless"])])
        st = cm.new_set(d, "", "wireguard", types=["wireguard", "amneziawg"])
        self.assertEqual((st["type"], st["types"], st["name"]), ("wireguard", ["wireguard", "amneziawg"],
                                                                 "Набор WireGuard + AmneziaWG"))
        cm.update_set(d, st["id"], types=["amneziawg"])
        self.assertEqual((st["type"], st["types"]), ("amneziawg", ["amneziawg"]))
        self.assertEqual(cm.set_types("all:vless", d), ["vless"])
        self.assertNotIn("from_app", json.dumps(d))                          # no link to application subgroups

    def test_sets_for_and_bind_do_not_narrow_the_type(self):
        d = cm.empty()
        mixed = cm.new_set(d, "WG+AWG", "wireguard", ["Proxy-240", "Proxy-5", "Proxy-1"],
                           types=["wireguard", "amneziawg", "vless"])
        only_v = cm.new_set(d, "V", "vless", ["Proxy-1"])
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-3")], nodes=self.NODES3)
        self.assertIn(mixed["id"], [s["id"] for s in cm.sets_for(d, "vless")])     # vless is among its types
        h = cm.bind_set(d, c, 1, mixed["id"], self.NODES3)
        self.assertEqual(h["type"], "vless")                                   # the hop's own type, not "wireguard"
        self.assertEqual(h["pool"], ["Proxy-3", "Proxy-1"])                     # only proxies of the hop's type
        self.assertFalse(cm.sync_sets(d, self.NODES3))
        self.assertEqual(c["hops"][1]["set"], mixed["id"])
        r = self.reserve_chain(d)
        fits = [s["id"] for s in cm.sets_for(d, hop_=r["hops"][1], nodes=self.NODES3)]
        self.assertEqual(fits, ["all:wireguard", "all:amneziawg", mixed["id"]])   # not the vless-only set
        self.assertNotIn(only_v["id"], fits)
        h = cm.bind_set(d, r, 1, mixed["id"], self.NODES3)
        self.assertNotIn("type", h)
        self.assertEqual(h["pool"], ["Proxy-240", "Proxy-5"])                   # WireGuard + AmneziaWG only
        with self.assertRaises(ValueError):
            cm.bind_set(d, r, 1, only_v["id"], self.NODES3)

    def test_fast_and_reserve_flags(self):
        d = cm.empty()
        c = cm.new_chain(d, [dict(P1), dict(WG)], nodes=self.NODES3)
        cm.set_hop_fast(c, 0, True)
        self.assertTrue(cm.hop_fast(c["hops"][0]))
        cm.set_hop_lock(c, 0, True)
        self.assertFalse(cm.hop_fast(c["hops"][0]))                            # 🔒: never picked
        with self.assertRaises(ValueError):
            cm.set_hop_reserve(c, 0, True, self.NODES3)                         # hop 1
        cm.set_hop_reserve(c, 1, True, self.NODES3)
        h = c["hops"][1]
        self.assertTrue(cm.hop_reserve(h) and cm.hop_auto(h))
        self.assertEqual(h["pool"], ["Proxy-240"])
        d2 = cm.normalize(d)
        self.assertTrue(d2["chains"][0]["hops"][0]["fast"] and d2["chains"][0]["hops"][1]["reserve"])
        with self.assertRaises(ValueError):
            cm.set_hop_reserve(cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-3")]), 1, True, self.NODES3)
        cm.set_hop_socket(c, 1, True)
        self.assertNotIn("reserve", c["hops"][1])                              # exclusive
        cm.replace_hop(c, 1, cm.hop("proxy", "Proxy-241"))
        self.assertTrue(c["hops"][1]["socket"])
        cm.set_hop_reserve(c, 1, True, self.NODES3)
        self.assertNotIn("socket", c["hops"][1])
        cm.replace_hop(c, 1, cm.hop("proxy", "Proxy-240"))
        self.assertEqual((c["hops"][1]["reserve"], c["hops"][1]["pool"]), (True, ["Proxy-240"]))

    def test_reserved_hop_is_never_the_node_hop_nor_a_conflict(self):
        d = cm.empty()
        c = self.reserve_chain(d)
        self.assertEqual(cm.decide_node_hop(c, self.NODES3), 0)               # the WireGuard node runs: still 0
        self.assertEqual(cm.wg_conflicts(c, self.NODES3), [])
        c5 = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-5")], nodes=self.NODES3)
        self.assertEqual(cm.decide_node_hop(c5, self.NODES3), 1)              # AmneziaWG: the node hop as before
        cm.set_hop_reserve(c5, 1, True, self.NODES3)
        self.assertEqual(cm.decide_node_hop(c5, self.NODES3), 0)
        self.assertEqual(cm.hop_problem(c5["hops"], 1, cm.hop("proxy", "Proxy-5"), self.NODES3), "")
        self.assertIn("только WireGuard", cm.hop_problem(c5["hops"], 1, cm.hop("proxy", "Proxy-3"), self.NODES3))

    def test_reserve_problem(self):
        d = cm.empty()
        c = self.reserve_chain(d)

        def why(sid, a=None):
            return cm.reserve_problem(sid, self.NODES3, a, d, c["id"])
        self.assertEqual(why("Proxy-240"), "")                                 # running: no reason
        self.assertIn("System_Proxy", why("Proxy-242"))
        self.assertIn("On-Bridge", why("Proxy-243"))
        self.assertIn("Telegram", why("Proxy-244"))
        self.assertIn("только WireGuard", why("Proxy-1"))
        a = apps()
        a["instances"][0]["apps"][0]["subs"].append({"proto": "wireguard", "proxies": ["Proxy-241"]})
        self.assertIn("подгруппе приложения", why("Proxy-241", a))
        c2 = self.reserve_chain(d, pool=["Proxy-240"])
        self.assertIn(c["name"], cm.reserve_problem("Proxy-240", self.NODES3, None, d, c2["id"]))   # earlier owner
        self.assertEqual(cm.reserve_problem("Proxy-240", self.NODES3, None, d, c["id"]), "")
        nodes = [dict(n, reserved={"chain": "chain-77", "name": "X"}) if n["sid"] == "Proxy-241" else n
                 for n in self.NODES3]
        self.assertEqual(cm.reserve_problem("Proxy-241", nodes, None, d, c["id"]), "")   # stale: not in data
        self.assertIn("X", cm.reserve_problem("Proxy-241", nodes, None, None, c["id"]))  # no data: NODE says

    def test_reserved_sids_and_nodes_to_stop(self):
        d = cm.empty()
        c = self.reserve_chain(d, pool=["Proxy-240", "Proxy-241", "Proxy-5", "Proxy-242"])
        c2 = self.reserve_chain(d, pool=["Proxy-241"])
        self.assertEqual(cm.reserved_sids(d, self.NODES3),
                         {"Proxy-240": c["id"], "Proxy-241": c["id"], "Proxy-5": c["id"]})
        self.assertEqual(cm.reserved_sids(d, self.NODES3, ids=[c2["id"]]), {})     # chain 1 owns them (data order)
        self.assertEqual(cm.reserved_sids(d, self.NODES3, ids=[]), {})
        stop = cm.nodes_to_stop(c, 1, self.NODES3)
        self.assertEqual([(x["sid"], x["port"]) for x in stop], [("Proxy-240", 1310), ("Proxy-5", 1320)])
        self.assertEqual(cm.nodes_to_stop(c, 1, self.NODES3, pool=["Proxy-241"]), [])
        cm.set_hop_lock(c, 1, True)
        self.assertEqual(cm.reserve_pool(c["hops"][1]), ["Proxy-240"])        # 🔒: only the current one

    def test_pool_candidates_of_a_reserved_hop(self):
        d = cm.empty()
        c = self.reserve_chain(d)
        sids = ["Proxy-240", "Proxy-241", "Proxy-5", "Proxy-242", "Proxy-1"]
        why = {x["sid"]: x["why"] for x in cm.pool_candidates(c, 1, sids, self.NODES3, None, d)}
        self.assertEqual(why["Proxy-240"], "")                                 # running WireGuard: no reason
        self.assertEqual(why["Proxy-5"], "")                                   # AmneziaWG: a private mihomo
        self.assertEqual(why["Proxy-241"], "")
        self.assertIn("System_Proxy", why["Proxy-242"])
        self.assertIn("только WireGuard", why["Proxy-1"])
        other = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-241")], nodes=self.NODES3)
        w2 = {x["sid"]: x["why"] for x in cm.pool_candidates(other, 1, ["Proxy-241"], self.NODES3, None, d)}
        self.assertIn("зарезервирован цепочкой", w2["Proxy-241"])              # an ordinary hop of another chain

    def test_clone_drops_reserve(self):
        d = cm.empty()
        c = self.reserve_chain(d)
        cl = cm.clone_chain(d, c["id"], self.NODES3)
        self.assertNotIn("reserve", cl["hops"][1])


if __name__ == "__main__":
    unittest.main()
