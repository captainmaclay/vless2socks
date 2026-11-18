"""Decisions of the user 10.11.2026 on 15.8 (SYSTEM_PROFILE_SPEC.md 15.8 B5, C8; 4.1 I3): a favorites bridge is
never shared by two chains or failover units (bridge_holders / bridge_taken, the earlier chain keeps it), no
sub-chains for OpenVPN, I3 by the server and by the exit IP on SP_PIN, duplicates of a server reported."""

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "mods" / "profiles", ROOT / "mods" / "chains"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import chains_failover as cf  # noqa: E402
import chains_model as cm  # noqa: E402
import system_profiles as sp  # noqa: E402
from vless2socks import chain_runtime  # noqa: E402


def n(sid, port, proto="vless", running=True, **kw):
    return dict({"sid": sid, "name": sid.lower(), "port": port, "proto": proto, "running": running}, **kw)


NODES = [n("N", 1300, "wireguard"), n("M", 1301, "wireguard"), n("K", 1302, "wireguard"),
         n("B1", 1310, bridge=True), n("F1", 1311), n("F2", 1312, "socks5"), n("F3", 1313),
         n("OV", 1320, "openvpn")]


class ExclusiveBridgesTest(unittest.TestCase):
    def setUp(self):
        self.d = cm.empty()
        for sid in ("N", "M", "K"):
            cm.make_onbridge_chain(self.d, sid, NODES)
        self.a = cm.new_set(self.d, "A", ["vless", "socks5"], ["F1", "F2", "F3"])["id"]
        cm.set_failover_sets(self.d, [self.a])            # the Bridge of new failover units (10.11.2026)

    def ch(self, sid):
        return cm.onbridge_chain(self.d, sid)

    def ref(self, sid):
        return self.ch(sid)["hops"][0]["ref"]

    def test_each_chain_takes_its_own_favorites_bridge(self):
        for sid in ("N", "M", "K"):
            cm.set_onbridge_source(self.d, sid, cm.BRIDGE_SRC_SETS, [self.a], NODES)
        self.assertEqual(sorted(self.ref(s) for s in ("N", "M", "K")), ["F1", "F2", "F3"])
        why = {c["sid"]: c["why"] for c in cm.pool_candidates(self.ch("M"), 0, nodes=NODES, data=self.d)}
        self.assertEqual(why[self.ref("M")], "")                               # its own bridge
        others = [s for s in ("F1", "F2", "F3") if s != self.ref("M")]
        self.assertTrue(all(why[s].startswith(cm.BRIDGE_TAKEN) for s in others), why)
        free = {c["sid"]: c["why"] for c in cm.pool_candidates(self.ch("M"), 0, nodes=NODES)}
        self.assertEqual(set(free.values()), {""})                             # without data: nothing known

    def test_the_group_source_is_not_bound_but_holds_its_bridge(self):
        st = cm.new_set(self.d, "B", "vless", ["B1", "F1"])["id"]
        self.assertEqual(self.ref("N"), "B1")                                  # N rides the group: B1
        h = cm.set_onbridge_source(self.d, "M", cm.BRIDGE_SRC_SETS, [st], NODES)
        self.assertEqual(h["ref"], "F1")                                       # M on favorites: not B1
        self.assertFalse(cm.favorites_bridge(self.ch("N")))
        self.assertTrue(cm.favorites_bridge(self.ch("M")))
        self.assertEqual(cm.bridge_taken(self.d, self.ch("N"), "F1"), "")    # the group chain is not bound

    def test_a_shared_bridge_yields_only_to_the_earlier_chain(self):
        for sid in ("N", "M"):
            cm.set_onbridge_source(self.d, sid, cm.BRIDGE_SRC_SETS, [self.a], NODES)
        shared = self.ref("N")
        self.ch("M")["hops"][0]["ref"] = shared                                # an old state: both on one bridge
        self.assertEqual(cm.bridge_taken(self.d, self.ch("N"), shared), "")    # N is earlier: it keeps it
        self.assertTrue(cm.bridge_taken(self.d, self.ch("M"), shared).startswith(cm.BRIDGE_TAKEN))

    def test_failover_units_never_share_a_favorites_bridge(self):
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.a], NODES)
        cm.set_onbridge_source(self.d, "M", cm.BRIDGE_SRC_SETS, [self.a], NODES)
        c = self.ch("N")
        sub = cf.add_sub(c, NODES, None, self.d)
        self.assertNotIn(sub["ref"], {self.ref("N"), self.ref("M")})          # the third one
        self.assertIn(sub["ref"], cm.bridge_holders(self.d, self.ch("M")))    # a unit is a holder too
        before = copy.deepcopy(c)
        with self.assertRaises(ValueError) as e:                               # no free bridge left
            cf.add_sub(c, NODES, None, self.d)
        self.assertIn("нет свободного моста", str(e.exception))
        self.assertEqual(c, before)                                            # nothing changed

    def test_ordinary_chain_with_favorites_on_hop_1(self):
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.a], NODES)
        taken = self.ref("N")
        c = cm.new_chain(self.d, hops=[{"kind": "proxy", "ref": taken, "auto": True, "pool": ["F1", "F2", "F3"],
                                        "sets": [self.a]}, cm.hop("proxy", "M")], nodes=NODES, auto=True)
        self.assertTrue(cm.favorites_bridge(c))
        self.assertTrue(cm.bridge_taken(self.d, c, taken))                     # the service chain is earlier
        plain = cm.new_chain(self.d, hops=[{"kind": "proxy", "ref": taken, "auto": True, "pool": ["F1", "F2"]},
                                           cm.hop("proxy", "K")], nodes=NODES, auto=True)
        self.assertFalse(cm.favorites_bridge(plain))                           # an own pool: not bound
        self.assertEqual(cm.bridge_taken(self.d, plain, taken), "")

    def test_work_proxy_wireguard_onbridge_shares_bridges(self):
        """17.11.2026: the On-Bridge of the Work_Proxy WG node (:1030) takes any live bridge, also a held one."""
        nodes = [dict(x, work_proxy=True) if x["sid"] == "M" else x for x in NODES]
        for sid in ("N", "M"):
            cm.set_onbridge_source(self.d, sid, cm.BRIDGE_SRC_SETS, [self.a], nodes)
        held = self.ref("N")
        self.assertTrue(cm.shares_bridges(self.ch("M"), nodes))
        self.assertFalse(cm.shares_bridges(self.ch("N"), nodes))                # an ordinary WG node: bound
        self.assertEqual(cm.bridge_taken(self.d, self.ch("M"), held, nodes), "")
        self.assertTrue(cm.bridge_taken(self.d, self.ch("M"), held).startswith(cm.BRIDGE_TAKEN))   # nodes unknown
        why = {c["sid"]: c["why"] for c in cm.pool_candidates(self.ch("M"), 0, nodes=nodes, data=self.d)}
        self.assertEqual(why[held], "")
        self.assertFalse(cm.shares_bridges(self.ch("M"), [dict(x, proto="vless") if x["sid"] == "M" else x
                                                          for x in nodes]))  # not WireGuard

    def test_chain_ending_at_a_node_socket_holds_no_bridge(self):
        """17.11.2026: chain-25 (hop 2 = the :1030 socket) does not hold its hop 1 against favorites chains."""
        cm.set_onbridge_source(self.d, "N", cm.BRIDGE_SRC_SETS, [self.a], NODES)
        free = [s for s in ("F1", "F2", "F3") if s != self.ref("N")][0]
        sock = cm.new_chain(self.d, hops=[{"kind": "proxy", "ref": free, "auto": True, "pool": ["F1", "F2", "F3"]},
                                          {"kind": "proxy", "ref": "K", "socket": True}], nodes=NODES, auto=True)
        self.assertTrue(cm.rides_node_socket(sock))
        self.assertNotIn(free, cm.bridge_holders(self.d, self.ch("N")))
        self.assertEqual(cm.bridge_taken(self.d, self.ch("N"), free, NODES), "")
        sock["hops"][1].pop("socket")
        self.assertFalse(cm.rides_node_socket(sock))
        self.assertIn(free, cm.bridge_holders(self.d, self.ch("N")))

    def test_openvpn_has_no_sub_chains(self):
        c = cm.new_chain(self.d, hops=[{"kind": "proxy", "ref": "F1", "auto": True, "pool": ["F1", "F3"]},
                                       cm.hop("proxy", "OV")], nodes=NODES, auto=True)
        self.assertTrue(cf.has_openvpn(c, NODES))
        self.assertEqual(cf.sub_problem(c, NODES), cf.OPENVPN_NO_SUBS)
        with self.assertRaises(ValueError):
            cf.add_sub(c, NODES, None, self.d)
        c["hops"][1] = cm.hop("proxy", "M")
        self.assertFalse(cf.has_openvpn(c, NODES))
        self.assertEqual(cf.sub_problem(c, NODES), "")


def node(sid, port, ip="", key="", system=True):
    return {"sid": sid, "listen": f"127.0.0.1:{port}", "system_proxy": system, "ip_shown": ip, "server_key": key}


class I3ServerAndIpTest(unittest.TestCase):
    def setUp(self):
        self.d = {"profiles": [], "next_id": 1, "locked_ids": []}
        for pid in (1, 2):
            sp.create(self.d, pid=pid)

    def test_same_server_is_refused(self):
        nodes = [node("Proxy-1", 1021, "1.1.1.1", "k1"), node("Proxy-2", 1022, "2.2.2.2", "k1")]
        sp.pin(self.d, 1, 1021, nodes)
        with self.assertRaises(sp.SystemProfileError) as e:
            sp.pin(self.d, 2, 1022, nodes)
        self.assertEqual(e.exception.code, "node_same_server")
        self.assertIn("Profile-1", e.exception.detail)
        self.assertIsNone(sp.get(self.d, 2)["pinned_port"])

    def test_same_exit_ip_is_refused_also_measured(self):
        nodes = [node("Proxy-1", 1021, "1.1.1.1", "k1"), node("Proxy-2", 1022, "1.1.1.1", "k2"),
                 node("Proxy-3", 1023, "", "k3")]
        sp.pin(self.d, 1, 1021, nodes)
        with self.assertRaises(sp.SystemProfileError) as e:
            sp.pin(self.d, 2, 1022, nodes)
        self.assertEqual(e.exception.code, "node_same_ip")
        with self.assertRaises(sp.SystemProfileError):
            sp.pin(self.d, 2, 1023, nodes, ip="1.1.1.1")                      # the IP measured by the caller
        sp.pin(self.d, 2, 1023, nodes)                                         # unknown IP, other server: ok
        self.assertEqual(sp.get(self.d, 2)["pinned_port"], 1023)

    def test_server_twins_and_key(self):
        nodes = [node("Proxy-1", 1021, key="k1"), node("Proxy-2", 1022, key="k1"), node("Proxy-3", 1023, key="")]
        self.assertEqual(sp.server_twins(nodes[0], nodes), ["Proxy-2"])
        self.assertEqual(sp.server_twins(nodes[2], nodes), [])
        a = chain_runtime.server_key("socks5://u:p@Host.example:1080")
        self.assertEqual(a, chain_runtime.server_key("socks5://x:y@host.example:1080"))   # secrets do not count
        self.assertNotEqual(a, chain_runtime.server_key("socks5://u:p@host.example:1081"))
        self.assertNotIn("host", a)
        self.assertEqual(chain_runtime.server_key("garbage"), "")


if __name__ == "__main__":
    unittest.main()
