"""A hop of several favorites (decision of the user 09.11.2026): a hop of a chain is either one proxy or SEVERAL
favorites sets at once, the auto-pick takes from the union of the chosen sets. chains_model: hop_sets, set_union,
sets_problem, sets_need_reserve, bind_sets / bind_set, sets_by_type, set_size, sync_sets, remove_set, set_users,
normalize, merge3, reserve_pool / nodes_to_stop; chain_strip: the note "⭐ A + B · N", fav_ids."""

import json
import tkinter as tk
import unittest

import chain_strip
import chains_model as cm

NODES = [
    {"sid": "Proxy-1", "name": "VLESS DE", "port": 1262, "proto": "vless", "running": True},
    {"sid": "Proxy-2", "name": "VLESS FI", "port": 1263, "proto": "vless", "running": False},
    {"sid": "Proxy-3", "name": "VLESS NL", "port": 1264, "proto": "vless", "running": True},
    {"sid": "Proxy-4", "name": "VLESS SE", "port": 1265, "proto": "vless", "running": False},
    {"sid": "Proxy-240", "name": "wg-NL", "port": 1310, "proto": "wireguard", "running": True},
    {"sid": "Proxy-241", "name": "wg-DE", "port": 1311, "proto": "wireguard", "running": False},
    {"sid": "Proxy-5", "name": "AWG", "port": 1320, "proto": "amneziawg", "running": True},
    {"sid": "Proxy-6", "name": "OVPN", "port": 1321, "proto": "openvpn", "running": False},
    {"sid": "Proxy-7", "name": "SOCKS US", "port": 1322, "proto": "socks5", "running": True},
]
BRIDGED = [dict(n, bridge=True) if n["sid"] == "Proxy-1" else n for n in NODES]
P1 = cm.hop("proxy", "Proxy-1")
WG = cm.hop("proxy", "Proxy-240")


def data_with_sets():
    d = cm.empty()
    a = cm.new_set(d, "Быстрые", "vless", ["Proxy-2", "Proxy-3"])
    b = cm.new_set(d, "Дом", "vless", ["Proxy-3", "Proxy-4"])
    w = cm.new_set(d, "Выходы WG", "wireguard", ["Proxy-241"])
    m = cm.new_set(d, "WG + AWG", "wireguard", ["Proxy-240", "Proxy-5"], types=["wireguard", "amneziawg"])
    o = cm.new_set(d, "OVPN", "openvpn", ["Proxy-6"])
    return d, a, b, w, m, o


class StorageTest(unittest.TestCase):
    def test_hop_sets_reads_new_and_old_forms(self):
        self.assertEqual(cm.hop_sets({"sets": ["set-3", "all:vless", "set-3", "bad", 5], "set": "set-3"}),
                         ["set-3", "all:vless"])
        self.assertEqual(cm.hop_sets({"set": "set-2"}), ["set-2"])                  # an old hop
        self.assertEqual(cm.hop_sets({"sets": ["set-1", "set-2"]}), ["set-1", "set-2"])
        self.assertEqual(cm.hop_sets({"sets": ["set-1", "set-2"], "set": "set-7"}), ["set-7"])   # an old writer
        self.assertEqual(cm.hop_sets({}), [])
        self.assertEqual(cm.hop_sets(None), [])
        self.assertEqual(cm.hop_sets({"sets": "set-1"}), [])

    def test_bind_writes_sets_and_the_first_as_set(self):
        d, a, b, *_ = data_with_sets()
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-3")], nodes=NODES)
        h = cm.bind_sets(d, c, 1, [a["id"], b["id"]], NODES)
        self.assertEqual((h["sets"], h["set"]), ([a["id"], b["id"]], a["id"]))
        cm.bind_sets(d, c, 1, [], NODES)
        self.assertNotIn("sets", h)
        self.assertNotIn("set", h)
        self.assertEqual(h["pool"], ["Proxy-3", "Proxy-2", "Proxy-4"])            # the last pool stays its own
        self.assertTrue(h["auto"])

    def test_normalize_cleans_sets(self):
        raw = {"sets": [{"id": "set-1", "name": "A", "type": "vless", "proxies": ["Proxy-1"]}],
               "chains": [{"id": "chain-1", "hops": [
                   {"kind": "proxy", "ref": "Proxy-1", "sets": ["set-1", "set-1", "set-9", "all:vless", "junk", 3],
                    "set": "set-1"},
                   {"kind": "proxy", "ref": "Proxy-2", "sets": ["set-9"], "set": "set-9"},
                   {"kind": "proxy", "ref": "Proxy-3", "set": "set-1"}]}]}
        d = cm.normalize(raw)
        h1, h2, h3 = d["chains"][0]["hops"]
        self.assertEqual((h1["sets"], h1["set"]), (["set-1", "all:vless"], "set-1"))
        self.assertNotIn("sets", h2)                          # only unknown ones: unbound
        self.assertNotIn("set", h2)
        self.assertEqual((h3["sets"], h3["set"]), (["set-1"], "set-1"))       # an old hop read as [set]
        self.assertEqual(cm.normalize(d), d)                                   # stable
        plain = cm.normalize({"chains": [{"id": "chain-1", "hops": [P1]}]})
        self.assertNotIn("sets", plain["chains"][0]["hops"][0])
        group = cm.normalize({"chains": [{"id": "chain-1", "hops": [{"kind": "group", "ref": "d1.vless",
                                                                     "sets": ["all:vless"]}]}]})
        self.assertNotIn("sets", group["chains"][0]["hops"][0])


class UnionTest(unittest.TestCase):
    def test_union_in_the_order_of_the_sets_without_repeats(self):
        d, a, b, w, m, _o = data_with_sets()
        self.assertEqual(cm.set_union(d, [a["id"], b["id"]], NODES), ["Proxy-2", "Proxy-3", "Proxy-4"])
        self.assertEqual(cm.set_union(d, [b["id"], a["id"]], NODES), ["Proxy-3", "Proxy-4", "Proxy-2"])
        self.assertEqual(cm.set_union(d, ["all:vless", a["id"]], NODES),
                         ["Proxy-1", "Proxy-2", "Proxy-3", "Proxy-4"])          # the built-in one by NODE_LIST
        self.assertEqual(cm.set_union(d, [w["id"], m["id"]], NODES, types=["wireguard"]),
                         ["Proxy-241", "Proxy-240"])
        self.assertEqual(cm.set_union(d, [m["id"], "set-99"], NODES), ["Proxy-240", "Proxy-5"])
        self.assertEqual(cm.set_union(d, [], NODES), [])
        self.assertEqual(cm.set_union(d, ["all:vless"], ()), [])                  # no NODE_LIST

    def test_set_size(self):
        d, a, _b, _w, m, _o = data_with_sets()
        self.assertEqual(cm.set_size(d, a["id"], NODES), 2)
        self.assertEqual(cm.set_size(d, "all:vless", NODES), 4)
        self.assertEqual(cm.set_size(d, "all:socks5", NODES), 1)
        self.assertEqual(cm.set_size(d, m["id"], NODES), 2)
        self.assertEqual(cm.set_size(d, "set-99", NODES), 0)
        self.assertEqual(cm.set_size(d, "all:vless", ()), 0)

    def test_sets_by_type(self):
        d, a, b, w, m, o = data_with_sets()
        cm.new_set(d, "аaa", "vless", ["Proxy-1"])                  # sorted by casefold
        groups = cm.sets_by_type(d, NODES)
        self.assertEqual([t for t, _ in groups], ["vless", "wireguard", "amneziawg", "socks5", "openvpn"])
        vless = dict(groups)["vless"]
        self.assertEqual([s["id"] for s in vless][0], "all:vless")
        self.assertEqual([s["name"] for s in vless[1:]], ["аaa", "Быстрые", "Дом"])     # Cyrillic "а" first
        self.assertEqual([s["n"] for s in vless], [4, 1, 2, 2])
        self.assertEqual([s["name"] for s in dict(groups)["wireguard"]], ["Все WireGuard", "WG + AWG", "Выходы WG"])
        self.assertEqual([s["id"] for s in dict(groups)["amneziawg"]], ["all:amneziawg"])   # a mixed set: its 1st type
        self.assertTrue(vless[0]["builtin"])
        vless[1]["name"] = "changed"                                # copies: data untouched
        self.assertEqual(a["name"], "Быстрые")
        nodes = [n for n in NODES if n["proto"] != "socks5"]
        self.assertNotIn("socks5", [t for t, _ in cm.sets_by_type(d, nodes)])    # no proxy, no user set
        self.assertEqual([t for t, _ in cm.sets_by_type(d, ())], ["vless", "wireguard", "openvpn"])
        self.assertEqual(cm.sets_by_type(cm.empty(), ()), [])


class ProblemTest(unittest.TestCase):
    def test_allowed_and_refused(self):
        d, a, b, w, m, o = data_with_sets()
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-3")], nodes=NODES)
        self.assertEqual(cm.sets_problem(c, 1, [a["id"], b["id"]], d, NODES), "")
        self.assertEqual(cm.sets_problem(c, 1, [a["id"]], d, NODES), "")                     # one set
        self.assertEqual(cm.sets_problem(c, 1, [], d, NODES), "")
        self.assertEqual(cm.sets_problem(c, 1, ["set-99"], d, NODES), "нет такого набора")
        self.assertEqual(cm.sets_problem(c, 5, [a["id"]], d, NODES), "нет такого звена")
        self.assertEqual(cm.sets_problem(c, 1, [a["id"], w["id"]], d, NODES), "")             # VLESS + WG allowed
        self.assertIn("только первым звеном", cm.sets_problem(c, 1, [o["id"]], d, NODES))  # type_problem
        self.assertEqual(cm.sets_problem(c, 0, [o["id"]], d, NODES), "")                     # bridge1: any type
        self.assertEqual(cm.sets_problem(c, 0, [w["id"], "all:amneziawg"], d, NODES), "")    # hop 1: any mix
        # hops 2..N of an ordinary chain: WireGuard + AmneziaWG may be mixed (a reserve to be turned on)
        self.assertEqual(cm.sets_problem(c, 1, [w["id"], "all:amneziawg"], d, NODES), "")
        self.assertEqual(cm.sets_problem(c, 1, [m["id"]], d, NODES), "")

    def test_group_service_reserve_socket(self):
        d, a, b, w, m, o = data_with_sets()
        g = cm.new_chain(d, [cm.hop("group", "discord1.vless"), dict(WG)])
        self.assertIn("группа", cm.sets_problem(g, 0, [a["id"]], d, NODES))
        svc = cm.make_onbridge_chain(d, "Proxy-240", BRIDGED)
        self.assertEqual(cm.sets_problem(svc, 1, [w["id"]], d, NODES), cm.SERVICE_LOCKED)
        r = cm.new_chain(d, [dict(P1), dict(WG)], nodes=NODES)
        cm.set_hop_reserve(r, 1, True, NODES)
        self.assertEqual(cm.sets_problem(r, 1, [w["id"], m["id"], "all:amneziawg"], d, NODES), "")
        self.assertIn("в резервном звене только WireGuard / AmneziaWG",
                      cm.sets_problem(r, 1, [w["id"], a["id"]], d, NODES))
        s = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-7")], nodes=NODES)
        cm.set_hop_socket(s, 1, True)
        self.assertEqual(cm.sets_problem(s, 1, [a["id"], w["id"], o["id"]], d, NODES), "")   # any types

    def test_typed_hop_and_a_set_of_several_types(self):
        d, a, b, w, m, o = data_with_sets()
        mixed = cm.new_set(d, "V+W", "vless", ["Proxy-1", "Proxy-240"], types=["vless", "wireguard"])
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-3")], nodes=NODES)
        self.assertEqual(cm.sets_problem(c, 1, [a["id"], mixed["id"]], d, NODES), "")   # every set has VLESS
        h = cm.bind_sets(d, c, 1, [a["id"], mixed["id"]], NODES)
        self.assertNotIn("type", h)                                    # the sets are mixed: no stored type
        self.assertEqual((cm.hop_type(h, NODES), h["pool"]), ("vless", ["Proxy-3", "Proxy-2", "Proxy-1", "Proxy-240"]))
        self.assertFalse(cm.sync_sets(d, NODES))

    def test_need_reserve(self):
        d, a, b, w, m, o = data_with_sets()
        c = cm.new_chain(d, [dict(P1), dict(WG)], nodes=NODES)
        self.assertTrue(cm.sets_need_reserve(c, 1, [w["id"], "all:amneziawg"], d, NODES))
        self.assertTrue(cm.sets_need_reserve(c, 1, [m["id"]], d, NODES))
        self.assertTrue(cm.sets_need_reserve(c, 1, ["all:amneziawg"], d, NODES))
        self.assertFalse(cm.sets_need_reserve(c, 1, [w["id"]], d, NODES))            # WireGuard only
        self.assertFalse(cm.sets_need_reserve(c, 1, [a["id"]], d, NODES))
        self.assertFalse(cm.sets_need_reserve(c, 0, [m["id"]], d, NODES))            # hop 1
        self.assertFalse(cm.sets_need_reserve(c, 1, [m["id"], a["id"]], d, NODES))   # VLESS among them
        self.assertFalse(cm.sets_need_reserve(c, 1, ["set-99"], d, NODES))
        cm.set_hop_reserve(c, 1, True, NODES)
        self.assertFalse(cm.sets_need_reserve(c, 1, [m["id"]], d, NODES))            # reserved already
        svc = cm.make_onbridge_chain(d, "Proxy-240", BRIDGED)
        self.assertFalse(cm.sets_need_reserve(svc, 1, [m["id"]], d, NODES))
        # the window asks with the nodes the reserve would stop - of the union
        pool = cm.set_union(d, [m["id"], w["id"]], NODES, types=list(cm.RESERVE_PROTOS))
        self.assertEqual([x["sid"] for x in cm.nodes_to_stop(c, 1, NODES, pool=pool)], ["Proxy-240", "Proxy-5"])


class BindTest(unittest.TestCase):
    def test_current_proxy_stays_when_in_the_union(self):
        d, a, b, *_ = data_with_sets()
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-4")], nodes=NODES)
        h = cm.bind_sets(d, c, 1, [a["id"], b["id"]], NODES)
        self.assertEqual(h["ref"], "Proxy-4")
        self.assertEqual(h["pool"], ["Proxy-4", "Proxy-2", "Proxy-3"])
        self.assertTrue(cm.hop_auto(h))
        self.assertEqual(h["type"], "vless")

    def test_first_of_the_union_takes_the_place(self):
        d, a, b, w, *_ = data_with_sets()
        c = cm.new_chain(d, [dict(P1), dict(WG)], nodes=NODES)
        h = cm.bind_sets(d, c, 1, [b["id"], a["id"]], NODES)            # a WireGuard hop gets VLESS favorites
        self.assertEqual((h["ref"], h["type"]), ("Proxy-3", "vless"))
        self.assertEqual(h["pool"], ["Proxy-3", "Proxy-4", "Proxy-2"])
        empty = cm.new_set(d, "пусто", "socks5", ["Proxy-1"])   # a VLESS proxy only
        with self.assertRaises(ValueError) as e:
            cm.bind_sets(d, c, 1, [empty["id"]], NODES)
        self.assertEqual(str(e.exception), "в наборах нет прокси")
        self.assertEqual(h["ref"], "Proxy-3")                          # unchanged

    def test_refused_and_mixed_type(self):
        d, a, b, w, m, o = data_with_sets()
        c = cm.new_chain(d, [dict(P1), dict(WG)], nodes=NODES)
        h_mix = cm.bind_sets(d, c, 1, [a["id"], w["id"]], NODES)          # VLESS + WireGuard allowed
        self.assertNotIn("type", h_mix)
        self.assertEqual(h_mix["pool"], ["Proxy-2", "Proxy-3", "Proxy-241"])
        c["hops"][1] = dict(WG)                                            # restore Proxy-240 for reserve check below
        with self.assertRaises(ValueError):
            cm.bind_sets(d, c, 1, [o["id"]], NODES)                       # OpenVPN not allowed on hop 2
        with self.assertRaises(ValueError):
            cm.bind_sets(d, c, 1, ["set-99"], NODES)
        with self.assertRaises(IndexError):
            cm.bind_sets(d, c, 9, [a["id"]], NODES)
        h = cm.bind_sets(d, c, 1, [w["id"], m["id"]], NODES)             # mixed sets: no stored type
        self.assertNotIn("type", h)
        self.assertEqual(h["pool"], ["Proxy-240", "Proxy-241", "Proxy-5"])
        self.assertTrue(cm.sets_need_reserve(c, 1, [w["id"], m["id"]], d, NODES))
        cm.set_hop_reserve(c, 1, True, NODES)
        h = cm.bind_sets(d, c, 1, [w["id"], m["id"]], NODES)
        self.assertEqual(cm.reserve_pool(h), ["Proxy-240", "Proxy-241", "Proxy-5"])
        self.assertEqual([x["sid"] for x in cm.nodes_to_stop(c, 1, NODES)], ["Proxy-240", "Proxy-5"])
        g = cm.new_chain(d, [cm.hop("group", "discord1.vless")])
        with self.assertRaises(ValueError):
            cm.bind_sets(d, g, 0, [a["id"]], NODES)

    def test_bind_set_wrapper_is_compatible(self):
        d, a, b, w, *_ = data_with_sets()
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-1")], nodes=NODES)
        h = cm.bind_set(d, c, 1, b["id"], NODES)                        # the current proxy stays (old behaviour)
        self.assertEqual((h["ref"], h["set"], h["sets"], h["pool"]),
                         ("Proxy-1", b["id"], [b["id"]], ["Proxy-1", "Proxy-3", "Proxy-4"]))
        with self.assertRaises(ValueError):
            cm.bind_set(d, c, 1, w["id"], NODES)                        # does not fit the hop's type
        cm.bind_set(d, c, 1, "", NODES)
        self.assertNotIn("set", h)
        self.assertNotIn("sets", h)

    def test_without_node_list(self):
        d, a, b, *_ = data_with_sets()
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-9")])
        h = cm.bind_sets(d, c, 1, ["all:vless", a["id"]], ())           # a built-in one: membership unknown
        self.assertEqual((h["ref"], h["pool"]), ("Proxy-9", ["Proxy-9", "Proxy-2", "Proxy-3"]))


class SyncRemoveUsersTest(unittest.TestCase):
    def test_sync_takes_the_union_of_all_sets(self):
        d, a, b, *_ = data_with_sets()
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-3")], nodes=NODES)
        cm.bind_sets(d, c, 1, [a["id"], "all:vless"], NODES)
        self.assertFalse(cm.sync_sets(d, NODES))
        cm.update_set(d, a["id"], proxies=["Proxy-2", "Proxy-3", "Proxy-9"])
        nodes = NODES + [{"sid": "Proxy-9", "name": "new", "port": 1290, "proto": "vless"}]
        self.assertTrue(cm.refresh(d, nodes))
        self.assertEqual(c["hops"][1]["pool"], ["Proxy-3", "Proxy-2", "Proxy-9", "Proxy-1", "Proxy-4"])
        self.assertFalse(cm.sync_sets(d, nodes))

    def test_sync_drops_a_set_that_no_longer_fits(self):
        d, a, b, *_ = data_with_sets()
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-3")], nodes=NODES)
        cm.bind_sets(d, c, 1, [a["id"], b["id"]], NODES)
        cm.update_set(d, b["id"], types=["socks5"])
        self.assertTrue(cm.sync_sets(d, NODES))
        h = c["hops"][1]
        self.assertEqual((h["sets"], h["set"]), ([a["id"]], a["id"]))
        self.assertEqual(h["pool"], ["Proxy-3", "Proxy-2"])
        d["sets"] = [s for s in d["sets"] if s["id"] != a["id"]]           # gone by hand
        self.assertTrue(cm.sync_sets(d, NODES))
        self.assertNotIn("sets", h)
        self.assertEqual(h["pool"], ["Proxy-3", "Proxy-2"])               # the last pool stays

    def test_remove_set_and_users(self):
        d, a, b, *_ = data_with_sets()
        c = cm.new_chain(d, [cm.hop("proxy", "Proxy-2"), cm.hop("proxy", "Proxy-3")], nodes=NODES)
        cm.bind_sets(d, c, 0, [a["id"], b["id"]], NODES)
        cm.bind_sets(d, c, 1, [b["id"]], NODES)
        self.assertEqual([i for _c, i in cm.set_users(d, b["id"])], [0, 1])
        self.assertEqual([i for _c, i in cm.set_users(d, a["id"])], [0])
        self.assertEqual(cm.remove_set(d, b["id"]), 2)
        h0, h1 = c["hops"]
        self.assertEqual((h0["sets"], h0["set"]), ([a["id"]], a["id"]))
        self.assertNotIn("sets", h1)
        self.assertNotIn("set", h1)
        self.assertEqual(h1["pool"], ["Proxy-3", "Proxy-4"])
        with self.assertRaises(KeyError):
            cm.remove_set(d, b["id"])

    def test_replace_hop_keeps_the_sets_and_socket_drops_them(self):
        d, a, b, *_ = data_with_sets()
        c = cm.new_chain(d, [dict(P1), cm.hop("proxy", "Proxy-3")], nodes=NODES)
        cm.bind_sets(d, c, 1, [a["id"], b["id"]], NODES)
        cm.replace_hop(c, 1, cm.hop("proxy", "Proxy-4"))
        h = c["hops"][1]
        self.assertEqual(h["sets"], [a["id"], b["id"]])
        cm.sync_sets(d, NODES)
        self.assertEqual(h["pool"], ["Proxy-4", "Proxy-2", "Proxy-3"])
        cm.set_hop_socket(c, 1, True)
        self.assertNotIn("sets", h)
        self.assertNotIn("set", h)

    def test_set_hop_type_drops_builtin_sets_of_another_type(self):
        d, a, *_ = data_with_sets()
        c = cm.new_chain(d, [dict(P1), dict(WG)], nodes=NODES)
        c["hops"][1]["sets"], c["hops"][1]["set"] = ["all:wireguard", "all:vless"], "all:wireguard"
        cm.set_hop_type(c, 1, "wireguard", nodes=NODES)
        self.assertEqual(c["hops"][1]["sets"], ["all:wireguard"])


class MergeTest(unittest.TestCase):
    def test_sets_of_a_hop_is_one_value(self):
        base = cm.normalize({"chains": [{"id": "chain-1", "hops": [
            {"kind": "proxy", "ref": "Proxy-1", "sets": ["all:vless", "all:socks5"], "set": "all:vless"}]}]})
        mine = json.loads(json.dumps(base))
        theirs = json.loads(json.dumps(base))
        mine["chains"][0]["hops"][0]["sets"] = ["all:vless", "set-2"]
        theirs["chains"][0]["hops"][0]["sets"] = ["set-3", "all:socks5"]
        for prefer, want in (("theirs", ["set-3", "all:socks5"]), ("mine", ["all:vless", "set-2"])):
            out = cm.merge3(base, mine, theirs, prefer)
            self.assertEqual(out["chains"][0]["hops"][0]["sets"], want)       # never mixed item by item
        only_mine = cm.merge3(base, mine, json.loads(json.dumps(base)))
        self.assertEqual(only_mine["chains"][0]["hops"][0]["sets"], ["all:vless", "set-2"])
        gone = json.loads(json.dumps(base))
        del gone["chains"][0]["hops"][0]["sets"]
        out = cm.merge3(base, gone, json.loads(json.dumps(base)), "mine")
        self.assertNotIn("sets", out["chains"][0]["hops"][0])
        # the "sets" of the data (the set definitions) still merge as before
        d0 = {"sets": [{"id": "set-1", "name": "A"}], "chains": []}
        d1 = {"sets": [{"id": "set-1", "name": "B"}], "chains": []}
        self.assertEqual(cm.merge3(d0, d1, d0)["sets"][0]["name"], "B")


class StripTest(unittest.TestCase):
    NODES = NODES

    def setUp(self):
        import settings_manager
        settings_manager.set_setting("language", "ru")
        chain_strip._KNOWN.clear()

    def view(self, ids):
        d, a, b, w, m, o = data_with_sets()
        c3 = cm.new_set(d, "Третий", "vless", ["Proxy-1"])
        named = {"a": a, "b": b, "c": c3, "all": {"id": "all:vless"}}
        c = cm.new_chain(d, [dict(P1), dict(WG)], nodes=NODES)
        cm.bind_sets(d, c, 0, [named[k]["id"] for k in ids], NODES)
        return chain_strip.view_of(c, {}, NODES, None, data=d).hops[0]

    def test_one_set(self):
        h = self.view(["a"])
        self.assertEqual((h.fav, h.fav_n, len(h.fav_ids)), ("Быстрые", 2, 1))
        self.assertEqual(h.note, "⭐ Быстрые · 2")
        self.assertEqual(chain_strip.compact_note(h), "⭐ Быстрые")

    def test_two_and_more_sets(self):
        h = self.view(["a", "b"])
        self.assertEqual(h.fav, "Быстрые + Дом")
        self.assertEqual(h.note, "⭐ Быстрые + Дом · 3")
        self.assertEqual(chain_strip.compact_note(h), "⭐ 2 набора · 3")
        h = self.view(["a", "b", "c", "all"])
        self.assertEqual(h.fav, "Быстрые + Дом + ещё 2")
        self.assertEqual(h.note, "⭐ Быстрые + Дом + ещё 2 · 4")
        self.assertEqual(chain_strip.compact_note(h), "⭐ 4 набора · 4")
        self.assertEqual(len(h.fav_ids), 4)

    def test_plural(self):
        hv = chain_strip.HopView("bridge1", "x", "VLESS", None, fav="A + B", fav_n=50, fav_ids=["s"] * 5,
                                 note="⭐ A + B · 50")
        self.assertEqual(chain_strip.compact_note(hv), "⭐ 5 наборов · 50")
        hv.fav_ids = ["s"] * 21
        self.assertEqual(chain_strip.compact_note(hv), "⭐ 21 набор · 50")

    def test_dict_roundtrip_and_old_dicts(self):
        h = self.view(["a", "b"])
        v = chain_strip.ChainView(id="chain-1", name="x", hops=[h])
        back = chain_strip.view_from_dict(json.loads(json.dumps(chain_strip.view_to_dict(v), ensure_ascii=False)))
        self.assertEqual(back, v)
        self.assertEqual(back.hops[0].fav_ids, h.fav_ids)
        old = chain_strip.view_from_dict({"id": "chain-1", "hops": [{"fav": "A", "fav_n": 2, "note": "⭐ A · 2"}]})
        self.assertEqual(old.hops[0].fav_ids, [])
        self.assertEqual(chain_strip.compact_note(old.hops[0]), "⭐ A")
        junk = chain_strip.view_from_dict({"id": "chain-1", "hops": [{"fav_ids": [1, None, "", "set-1"]}]})
        self.assertEqual(junk.hops[0].fav_ids, ["set-1"])
        self.assertEqual(chain_strip.view_from_dict({"id": "chain-1", "hops": [{"fav_ids": "x"}]}).hops[0].fav_ids,
                         [])

    def test_compact_strip_draws_it(self):
        h = self.view(["a", "b"])
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        s = chain_strip.ChainStrip(root, chain_strip.ChainView(id="chain-1", name="x", hops=[h]), compact=True)
        self.assertIn("⭐ 2 набора · 3", s.widgets["hop_proto:0"].cget("text"))


if __name__ == "__main__":
    unittest.main()
