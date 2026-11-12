"""overview_filter: the Overview filter by type / group / favorites set and the sort by type (no Tk)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import overview_filter as ovf
import proxy_groups


class Inst:
    def __init__(self, name, url, sid="", groups=()):
        self.name = name
        self.cfg = {"url": url, "sid": sid}
        self.groups = list(groups)

    def get_group_ids(self, known=None):
        return [g for g in self.groups if known is None or g in known]

    def __repr__(self):
        return self.name


WG_CONF = "[Interface]\nPrivateKey = x\nAddress = 10.0.0.2/32\n[Peer]\nEndpoint = 1.2.3.4:51820\n"
AWG_CONF = "[Interface]\nPrivateKey = x\nJc = 4\nS1 = 10\nH1 = 1\n[Peer]\nEndpoint = 1.2.3.4:51820\n"


def sample():
    return [
        Inst("wg1", "wg://a", "Proxy-1", ["g-fin"]),
        Inst("v1", "vless://a", "Proxy-2", ["g-fin"]),
        Inst("awg1", AWG_CONF, "Proxy-3"),
        Inst("v2", "vless://b", "Proxy-4", ["g-de"]),
        Inst("x1", "trojan://zzz", "Proxy-5"),
        Inst("wg2", WG_CONF, "Proxy-6", ["g-fin", "g-de"]),
        Inst("s1", "socks5://h:1", "Proxy-7"),
    ]


GROUPS = [{"id": "g-fin", "name": "finland"}, {"id": "g-de", "name": "germany"}]
SETS = [
    {"id": "set-1", "name": "Быстрые WG", "types": ["wireguard", "amneziawg"],
     "proxies": ["Proxy-1", "Proxy-3", "Proxy-2"]},          # Proxy-2 is vless: not of the set's types
    {"id": "set-2", "name": "VLESS NL", "types": ["vless"], "proxies": ["Proxy-4", "Proxy-404"]},
]


def names(insts):
    return [i.name for i in insts]


class ParseTests(unittest.TestCase):
    def test_parse_junk_is_all(self):
        for raw in (None, 1, "x", [], {"ref": 5}, {"ref": "bogus"}, {"ref": "type:"}, {"ref": "set:"}):
            self.assertEqual(ovf.parse(raw), ("", False), raw)

    def test_parse_and_dump_roundtrip(self):
        for ref, by_type in (("", True), ("type:vless", False), ("group:g-fin", True), ("set:set-2", False)):
            self.assertEqual(ovf.parse(ovf.dump(ref, by_type)), (ref, by_type))

    def test_load_save_use_settings_key(self):
        store = {}
        ovf.save("group:g-fin", True, set_=store.__setitem__)
        self.assertEqual(list(store), [ovf.SETTINGS_KEY])
        self.assertEqual(ovf.load(get=lambda k, d=None: store.get(k, d)), ("group:g-fin", True))
        self.assertEqual(ovf.load(get=lambda k, d=None: (_ for _ in ()).throw(OSError())), ("", False))


class ProtoTests(unittest.TestCase):
    def test_proto_of(self):
        got = {i.name: ovf.proto_of(i) for i in sample()}
        self.assertEqual(got, {"wg1": "wireguard", "v1": "vless", "awg1": "amneziawg", "v2": "vless",
                               "x1": ovf.OTHER, "wg2": "wireguard", "s1": "socks5"})

    def test_proto_cached_while_url_same(self):
        inst = Inst("v", "vless://a")
        with mock.patch.object(proxy_groups, "proto_of_cfg", wraps=proxy_groups.proto_of_cfg) as spy:
            for _ in range(5):
                self.assertEqual(ovf.proto_of(inst), "vless")
            self.assertEqual(spy.call_count, 1)
            inst.cfg["url"] = "wg://b"
            self.assertEqual(ovf.proto_of(inst), "wireguard")
            self.assertEqual(spy.call_count, 2)

    def test_sort_by_type_is_stable(self):
        got = names(ovf.sort_by_type(sample()))
        self.assertEqual(got, ["v1", "v2", "wg1", "wg2", "awg1", "s1", "x1"])

    def test_type_order_follows_type_categories(self):
        self.assertEqual(ovf.TYPE_ORDER, tuple(c["proto"] for c in proxy_groups.TYPE_CATEGORIES))
        self.assertIn("amneziawg", ovf.TYPE_ORDER)

    def test_ports_text_names_the_upstream_type(self):
        """The card line: SOCKS5/HTTP is the local inbound of every proxy; the type (AmneziaWG...) goes first."""
        tail = "HTTP: 127.0.0.1:11324"
        line = lambda url: ovf.ports_text(Inst("p", url), "127.0.0.1", 1324, tail)
        self.assertEqual(line("amneziawg://185.107.56.153:51820/?pk=x"),
                         "AmneziaWG · SOCKS5: 127.0.0.1:1324  |  HTTP: 127.0.0.1:11324")
        self.assertTrue(line("awg://h:1").startswith("AmneziaWG · "))
        self.assertTrue(line(AWG_CONF).startswith("AmneziaWG · "))
        self.assertTrue(line(WG_CONF).startswith("WireGuard · "))
        self.assertTrue(line("wireguard://h:1").startswith("WireGuard · "))
        self.assertTrue(line("vless://a").startswith("VLESS · "))
        self.assertTrue(line("socks5://h:1").startswith("SOCKS5 · SOCKS5: "))
        self.assertEqual(line("trojan://zzz"), "SOCKS5: 127.0.0.1:1324  |  HTTP: 127.0.0.1:11324")   # unknown


class FilterTests(unittest.TestCase):
    def test_all_keeps_pool_and_order(self):
        pool = sample()
        self.assertEqual(ovf.apply(pool, "", False, GROUPS, SETS), pool)
        self.assertIsNone(ovf.predicate("", GROUPS, SETS))

    def test_by_type(self):
        self.assertEqual(names(ovf.apply(sample(), "type:vless", False)), ["v1", "v2"])
        self.assertEqual(names(ovf.apply(sample(), "type:amneziawg", False)), ["awg1"])
        self.assertEqual(names(ovf.apply(sample(), "type:wireguard", False)), ["wg1", "wg2"])
        self.assertEqual(names(ovf.apply(sample(), "type:other", False)), ["x1"])

    def test_by_group_uses_given_member_ids(self):
        pool = sample()
        member = {i: i.get_group_ids() for i in pool}
        self.assertEqual(names(ovf.apply(pool, "group:g-fin", False, GROUPS, (), member.get)), ["wg1", "v1", "wg2"])
        # without member_ids: inst.get_group_ids(known)
        self.assertEqual(names(ovf.apply(pool, "group:g-de", True, GROUPS)), ["v2", "wg2"])

    def test_by_set_members_of_set_types(self):
        self.assertEqual(names(ovf.apply(sample(), "set:set-1", False, GROUPS, SETS)), ["wg1", "awg1"])
        self.assertEqual(names(ovf.apply(sample(), "set:set-2", False, GROUPS, SETS)), ["v2"])

    def test_deleted_target_shows_all(self):
        pool = sample()
        for ref in ("group:gone", "set:set-9", "type:trojan"):
            self.assertIsNone(ovf.predicate(ref, GROUPS, SETS), ref)
            self.assertEqual(ovf.apply(pool, ref, False, GROUPS, SETS), pool)

    def test_filter_then_sort_by_type(self):
        got = ovf.apply(sample(), "group:g-fin", True, GROUPS)
        self.assertEqual(names(got), ["v1", "wg1", "wg2"])

    def test_set_resolved_once_per_predicate(self):
        test = ovf.predicate("set:set-1", GROUPS, SETS)
        with mock.patch.object(ovf, "set_member_sids", side_effect=AssertionError("per card")):
            self.assertEqual([test(i) for i in sample()], [True, False, True, False, False, False, False])

    def test_resolve(self):
        self.assertEqual(ovf.resolve("group:g-fin", GROUPS, SETS)["name"], "finland")
        self.assertEqual(ovf.resolve("set:set-2", GROUPS, SETS)["name"], "VLESS NL")
        self.assertEqual(ovf.resolve("type:amneziawg", GROUPS, SETS)["name"], "AmneziaWG")
        self.assertEqual(ovf.resolve("type:other", GROUPS, SETS)["name"], "")


class SetsTests(unittest.TestCase):
    def test_user_sets_of_chains_data(self):
        data = {"sets": [{"id": "set-1", "name": "A", "type": "vless", "proxies": ["Proxy-1", 5]},
                         {"id": "set-2", "name": "B", "type": "wireguard", "types": ["wireguard", "amneziawg"],
                          "proxies": []}, "junk", {"name": "no id"}]}
        got = ovf.user_sets(data)
        self.assertEqual([s["id"] for s in got], ["set-1", "set-2"])
        self.assertEqual(got[0]["types"], ["vless"])
        self.assertEqual(got[0]["proxies"], ["Proxy-1"])
        self.assertEqual(got[1]["types"], ["wireguard", "amneziawg"])
        self.assertEqual(ovf.user_sets(None), [])
        self.assertEqual(ovf.user_sets({"sets": "x"}), [])

    def test_load_sets_reads_chains_model(self):
        import chains_model
        raw = {"version": chains_model.VERSION, "chains": [],
               "sets": [{"id": "set-3", "name": "Мои", "type": "vless", "proxies": ["Proxy-2"]}]}
        with mock.patch.object(chains_model, "load", return_value=chains_model.normalize(raw)):
            got = ovf.load_sets()
        self.assertEqual([(s["id"], s["name"], s["proxies"]) for s in got], [("set-3", "Мои", ["Proxy-2"])])
        with mock.patch.object(chains_model, "load", side_effect=RuntimeError):
            self.assertEqual(ovf.load_sets(), [])


class OptionsTests(unittest.TestCase):
    def test_options_sections_and_counts(self):
        opts = ovf.options(sample(), GROUPS, SETS)
        self.assertEqual(opts[0], {"section": "all", "ref": "", "icon": "", "name": "", "count": 7})
        types = {o["ref"]: o["count"] for o in opts if o["section"] == "type"}
        self.assertEqual(types, {"type:vless": 2, "type:wireguard": 2, "type:amneziawg": 1, "type:socks5": 1,
                                 "type:openvpn": 0, "type:other": 1})
        groups = [(o["name"], o["count"]) for o in opts if o["section"] == "group"]
        self.assertEqual(groups, [("finland", 3), ("germany", 2)])
        sets_ = [(o["ref"], o["count"]) for o in opts if o["section"] == "set"]
        self.assertEqual(sets_, [("set:set-1", 2), ("set:set-2", 1)])
        self.assertEqual([o["section"] for o in opts],
                         sorted((o["section"] for o in opts), key=["all", "type", "group", "set"].index))

    def test_no_other_type_entry_when_all_known(self):
        opts = ovf.options([Inst("v", "vless://a")], [], [])
        self.assertNotIn("type:other", [o["ref"] for o in opts])


if __name__ == "__main__":
    unittest.main()
