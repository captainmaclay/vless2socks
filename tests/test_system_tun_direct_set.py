"""The direct set of the main node "Главный узел - прямые" (build/system_tun_brief.md, addendum): the model
(chains_model), the probe with a replaceable prober (vless2socks.direct_probe - no xray, no network here), the host
tick (gui.VlessApp on a fake app) and the host_web ops settings.system_tun_*."""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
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
from vless2socks import direct_probe as dp  # noqa: E402

NODES = [{"sid": "P1", "proto": "vless", "port": 1080, "running": False, "name": "kz1"},
         {"sid": "P2", "proto": "vless", "port": 1081, "running": True, "name": "ru1"},
         {"sid": "P3", "proto": "vless", "port": 1084, "running": True, "name": "de1"},
         {"sid": "W1", "proto": "wireguard", "port": 1082, "running": True, "name": "wg"},
         {"sid": "S1", "proto": "socks5", "port": 1083, "running": True, "name": "socks"}]
VLESS = "vless://11111111-2222-3333-4444-555555555555@{h}:443?type=tcp&security=tls&sni={h}#t"
SETTING = {"enabled": True, "port": 1888, "tun_name": "v2s-system"}


class SetModelTest(unittest.TestCase):
    def test_made_once_and_survives_normalize(self):
        data = cm.empty()
        s, made = cm.ensure_direct_set(data)
        self.assertTrue(made)
        self.assertEqual((s["name"], s["type"], s["service"], s["proxies"], s["auto"]),
                         ("Главный узел - прямые", "vless", cm.SERVICE_DIRECT_SET, [], []))
        self.assertEqual(cm.ensure_direct_set(data), (s, False))
        cm.apply_direct_probe(data, {"P1": True}, NODES)
        cm.direct_set_add(data, "P2", NODES)
        twin = dict(s, id="set-9", proxies=["P3"])                 # a second service set: an ordinary one
        data["sets"].append(twin)
        n = cm.normalize(data)
        got = cm.direct_set(n)
        self.assertEqual((got["id"], got["proxies"], got["auto"]), (s["id"], ["P1", "P2"], ["P1"]))
        self.assertEqual(len([x for x in n["sets"] if x.get("service")]), 1)
        self.assertIs(cm.find_set(data, s["id"]), s)               # an ordinary favorites set for the windows

    def test_probe_result_auto_and_manual(self):
        data = cm.empty()
        info = cm.apply_direct_probe(data, {"P1": True, "P2": True, "P3": False, "W1": True}, NODES)
        self.assertEqual((info["added"], info["removed"], info["alive"], info["changed"]),
                         (["P1", "P2"], [], 2, True))               # W1 is not VLESS: never a member
        self.assertEqual(cm.direct_set_sids(data, NODES), ["P1", "P2"])
        self.assertEqual(cm.direct_set_mode(data, "P1"), "auto")
        cm.direct_set_add(data, "P3", NODES)                        # by hand
        cm.direct_set_add(data, "P2", NODES)                        # an auto one made manual
        self.assertEqual([cm.direct_set_mode(data, x) for x in ("P1", "P2", "P3", "W1")],
                         ["auto", "manual", "manual", ""])
        # a re-probe: auto P1 failed -> leaves; manual P2 / P3 failed -> stay
        info = cm.apply_direct_probe(data, {"P1": False, "P2": False, "P3": False, "X": True}, NODES + [
            {"sid": "X", "proto": "vless", "port": 1090}])
        self.assertEqual((info["added"], info["removed"]), (["X"], ["P1"]))
        self.assertEqual(cm.direct_set_sids(data), ["P2", "P3", "X"])
        same = cm.apply_direct_probe(data, {"P2": False, "X": True}, NODES + [{"sid": "X", "proto": "vless"}])
        self.assertFalse(same["changed"])

    def test_outage_removes_nothing_gone_node_leaves(self):
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P2": True}, NODES)
        info = cm.apply_direct_probe(data, {"P1": False, "P2": False, "P3": False}, NODES)   # no network at all
        self.assertTrue(info["outage"])
        self.assertEqual((info["removed"], cm.direct_set_sids(data)), ([], ["P1", "P2"]))
        info = cm.apply_direct_probe(data, {"P2": True}, [n for n in NODES if n["sid"] != "P1"])   # P1 deleted
        self.assertEqual((info["removed"], cm.direct_set_sids(data)), (["P1"], ["P2"]))

    def test_manual_add_remove_and_guards(self):
        data = cm.empty()
        with self.assertRaisesRegex(ValueError, "только узлы VLESS"):
            cm.direct_set_add(data, "W1", NODES)
        with self.assertRaisesRegex(ValueError, "нет узла"):
            cm.direct_set_add(data, "nope", NODES)
        s = cm.direct_set_add(data, "P1", NODES)
        self.assertTrue(cm.direct_set_remove(data, "P1"))
        self.assertFalse(cm.direct_set_remove(data, "P1"))
        with self.assertRaisesRegex(ValueError, "удалить нельзя"):
            cm.remove_set(data, s["id"])
        cm.apply_direct_probe(data, {"P1": True}, NODES)
        cm.update_set(data, s["id"], proxies=["P1", "P2"], types=["wireguard"])   # the favorites window
        self.assertEqual((s["types"], s["auto"], cm.direct_set_mode(data, "P2")), (["vless"], ["P1"], "manual"))

    def test_view_problem_and_warning(self):
        data = cm.empty()
        v = cm.direct_set_view(data, NODES)
        self.assertEqual((v["set"], v["items"], v["problem"], v["alive"]), (None, [], cm.NO_DIRECT, None))
        cm.apply_direct_probe(data, {"P1": True}, NODES)
        cm.direct_set_add(data, "P2", NODES)
        probe = {"results": {"P1": {"ok": True, "ms": 120, "error": "", "at": 1000.0},
                             "P2": {"ok": False, "ms": None, "error": "таймаут", "at": 1000.0}}}
        v = cm.direct_set_view(data, NODES, {"P1": ("kz1.example", 443), "P2": ("ru1.example", 8443)}, probe)
        self.assertEqual(v["items"][0], {"sid": "P1", "name": "kz1", "host": "kz1.example", "port": 443,
                                         "mode": "auto", "ok": True, "ms": 120, "error": "", "at": 1000.0})
        self.assertEqual((v["items"][1]["mode"], v["items"][1]["ok"], v["items"][1]["error"]),
                         ("manual", False, "таймаут"))
        self.assertEqual((v["total"], v["manual"], v["alive"], v["problem"], v["warning"]),
                         (2, 1, 1, "", cm.DIRECT_FEW))               # fewer than 2 alive
        probe["results"]["P2"]["ok"] = True
        self.assertEqual(cm.direct_set_view(data, NODES, probe=probe)["warning"], "")
        json.dumps(v)


class ChainTest(core._Settings):
    def test_empty_set_no_chain_then_made_from_set(self):
        data = cm.empty()
        self.assertEqual(cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True), (None, True))
        self.assertIsNotNone(cm.direct_set(data))
        self.assertEqual(cm.system_tun_problem(data, NODES), cm.NO_DIRECT)
        cm.apply_direct_probe(data, {"P1": True, "P3": True, "P2": False}, NODES)
        chain, changed = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        self.assertTrue(changed)
        h = chain["hops"][0]
        self.assertEqual((h["ref"], h["pool"], h["sets"], h["auto"]),
                         ("P3", ["P3", "P1"], [cm.direct_set(data)["id"]], True))     # P2 is NOT in the pool
        self.assertEqual(cm.system_tun_problem(data, NODES), "")
        self.assertEqual(cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True), (chain, False))
        self.assertFalse(cm.sync_sets(data, NODES))                # the two writers agree: no flip-flop
        self.assertEqual(cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True), (chain, False))

    def old_chain(self):
        """The chain as the first version made it: hop 1 bound to "Все VLESS"."""
        data = cm.empty()
        first = {"kind": "proxy", "ref": "P2", "auto": True, "pool": ["P2", "P1", "P3"], "sets": ["all:vless"],
                 "set": "all:vless"}
        chain = cm.new_chain(data, hops=[first], name="Главный узел")
        chain.update(named=True, service=cm.SERVICE_SYSTEM_TUN, port=1888)
        return data, chain

    def test_chain_on_all_vless_is_kept(self):
        """17.11.2026 (decision of the user): a set chosen for hop 1 - also "Все VLESS" - is never rebound to the
        direct set; every candidate of hop 1 goes out directly (through the TUN it would loop into the main node)."""
        data, chain = self.old_chain()
        cm.apply_direct_probe(data, {"P1": True, "P3": True, "P2": False}, NODES)
        before = json.dumps(chain["hops"][0], sort_keys=True)
        _c, changed = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        self.assertFalse(changed)
        h = chain["hops"][0]
        self.assertEqual(json.dumps(h, sort_keys=True), before)
        self.assertEqual(cm.main_hop1_user_sets(data), ["all:vless"])
        self.assertEqual(cm.system_tun_direct_sids(data, NODES), ["P2", "P1", "P3"])
        self.assertEqual(set(cm.tun_direct_plan(data, NODES)), {"P1", "P2", "P3"})

    def user_set_chain(self):
        """The main node made on the direct set {P1, P3}, then the user picks his own set {P2, P1} for hop 1 (as the
        GUI does: set_hop_sets + sync_sets) and makes P2 current."""
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P3": True, "P2": False}, NODES)
        chain, _ = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        top = cm.new_set(data, "vless-top", "vless")
        cm.update_set(data, top["id"], proxies=["P2", "P1"])
        h = chain["hops"][0]
        h["sets"], h["set"], h["ref"] = [top["id"]], top["id"], "P2"
        cm.sync_sets(data, NODES)
        return data, chain, top

    def test_user_set_survives_refresh(self):
        data, chain, top = self.user_set_chain()
        h = chain["hops"][0]
        self.assertEqual((h["sets"], h["ref"], h["pool"]), ([top["id"]], "P2", ["P2", "P1"]))
        self.assertEqual(cm.main_hop1_user_sets(data, chain), [top["id"]])
        for _ in range(3):                       # the host tick / the Watcher step / a restart: nothing is rebound
            self.assertEqual(cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True), (chain, False))
            self.assertEqual(cm.ensure_system_tun_chain(data, NODES, port=1888, create=False), (chain, False))
            self.assertFalse(cm.sync_sets(data, NODES))
        n = cm.normalize(json.loads(json.dumps(data)))                         # a load / migration
        self.assertEqual(cm.ensure_system_tun_chain(n, NODES, port=1888, enabled=True)[1], False)
        self.assertEqual(cm.system_tun_chain(n)["hops"][0]["sets"], [top["id"]])
        self.assertEqual((h["sets"], h["ref"], h["pool"]), ([top["id"]], "P2", ["P2", "P1"]))
        # P2 does not work directly, but it is hop 1 of the main node: direct (never into its own TUN); P3 of the
        # direct set too - the fallback of hop 1 when the user's sets are all dead (17.11.2026)
        self.assertEqual(cm.system_tun_direct_sids(data, NODES), ["P2", "P1", "P3"])
        self.assertEqual(cm.system_tun_problem(data, NODES), "")
        # the "⏭ next from the favorites" button walks ONLY the user's set (P3 of the direct set never comes up)
        self.assertEqual(cm.next_sets(chain, 0), [top["id"]])
        self.assertEqual(cm.next_set_node(data, chain, 0, NODES), "P1")
        h["ref"] = "P1"
        self.assertEqual(cm.next_set_node(data, chain, 0, NODES), "P2")

    def test_user_set_main_node_needed_without_direct_set(self):
        data, chain, top = self.user_set_chain()
        for sid in list(cm.direct_set_sids(data)):                             # the direct set emptied
            cm.direct_set_remove(data, sid)
        self.write(system_tun={"enabled": True})
        self.assertEqual(cm.system_tun_problem(data, NODES), "")
        self.assertIn(chain["id"], cm.needed(data, None))
        servers = {"P1": ("a.example", 443), "P2": ("b.example", 443), "P3": ("c.example", 443)}
        st = cm.leakguard_state(data, SETTING, servers, resolve=lambda h: ["9.9.9.9"], nodes=NODES)
        self.assertTrue(st["enabled"])
        self.assertEqual([p["sid"] for p in st["pool"]], ["P2", "P1"])
        self.assertEqual(cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)[0]["hops"][0]["sets"],
                         [top["id"]])

    def test_back_to_default_when_sets_cleared(self):
        data, chain, _top = self.user_set_chain()
        cm._store_sets(chain["hops"][0], [])                                   # the user took every set off
        self.assertEqual(cm.main_hop1_user_sets(data, chain), [])
        _c, changed = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        self.assertTrue(changed)
        h = chain["hops"][0]
        self.assertEqual((h["sets"], h["ref"], h["pool"]), ([cm.direct_set(data)["id"]], "P3", ["P3", "P1"]))
        self.assertEqual(cm.system_tun_direct_sids(data, NODES), ["P3", "P1"])  # the direct set: only members

    def test_member_removed_leaves_pool_and_direct(self):
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P2": True, "P3": True}, NODES)
        chain, _ = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        self.assertEqual(chain["hops"][0]["ref"], "P2")
        cm.apply_direct_probe(data, {"P1": True, "P2": False, "P3": True}, NODES)
        self.assertEqual(cm.system_tun_direct_sids(data, NODES), ["P1", "P3"])   # at once, before the chain follows
        cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        self.assertEqual((chain["hops"][0]["ref"], chain["hops"][0]["pool"]), ("P3", ["P3", "P1"]))
        chain["hops"][0]["lock"] = True                                       # the lock does not hold a stranger
        cm.apply_direct_probe(data, {"P1": True, "P3": False}, NODES)
        cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        self.assertEqual(chain["hops"][0]["ref"], "P1")

    def test_bridges_of_other_chains_go_through_the_main_node(self):
        """17.11.2026 (decision of the user): the probe put bridges into the direct set; an On-Bridge chain on such a
        bridge goes THROUGH the main node - the bridge is direct only while it is hop 1 of the main node (or of a
        chain "Прямой режим"); the main node never picks a bridge another chain holds (bridge_taken)."""
        nodes = NODES + [{"sid": "B1", "proto": "vless", "port": 1090, "running": True, "bridge": True},
                         {"sid": "B2", "proto": "vless", "port": 1091, "running": True, "bridge": True},
                         {"sid": "N1", "proto": "vless", "port": 1092, "running": True},
                         {"sid": "N2", "proto": "vless", "port": 1093, "running": True}]
        data = cm.empty()
        cm.apply_direct_probe(data, {"P2": True, "B1": True, "B2": True}, nodes)
        main, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True)
        self.assertEqual(main["hops"][0]["ref"], "P2")
        self.assertEqual(cm.system_tun_direct_sids(data, nodes), ["P2", "B1", "B2"])   # idle candidates: direct
        ob = cm.make_onbridge_chain(data, "N1", nodes, pref="B1")
        self.assertEqual(ob["hops"][0]["ref"], "B1")
        self.assertEqual(cm.tun_held_sids(data), {"B1"})            # its entry (N1 is dialled through it)
        self.assertEqual(cm.system_tun_direct_sids(data, nodes), ["P2", "B2"])          # B1 -> through the TUN
        self.assertNotIn("B1", cm.tun_direct_plan(data, nodes))
        why = {c["sid"]: c["why"] for c in cm.pool_candidates(main, 0, nodes=nodes, data=data)}
        self.assertTrue(why["B1"].startswith(cm.BRIDGE_TAKEN))                         # (a): never picked
        self.assertEqual(why["B2"], "")
        # the main node switched to B1 anyway: B1 is its hop 1 -> direct at once (never into its own TUN)
        main["hops"][0]["ref"] = "B1"
        self.assertEqual(cm.system_tun_current_sids(data), ["B1"])
        self.assertEqual(cm.system_tun_direct_sids(data, nodes)[0], "B1")
        self.assertEqual(cm.tun_direct_plan(data, nodes)["B1"], [("main", "B1")])
        main["hops"][0]["ref"] = "P2"
        # "Прямой режим" of the service chain: its CURRENT bridge direct
        cm.set_tun_bypass(data, ob["id"], True)
        self.assertEqual(cm.tun_held_sids(data), set())
        self.assertEqual(cm.tun_direct_plan(data, nodes)["B1"], [("main", "B1"), ("chain", ob["id"])])
        cm.set_tun_bypass(data, ob["id"], False)
        # a failover unit of the main node: its bridge is direct (a candidate held elsewhere is not)
        main.setdefault("subs", []).append({"id": "unit-2", "ref": "B2", "port": 0, "bridge_port": 0,
                                            "hop": {"kind": "proxy", "ref": "B2", "auto": True, "pool": ["B2", "B1"]}})
        self.assertEqual(cm.system_tun_current_sids(data), ["P2", "B2"])
        self.assertEqual(cm.system_tun_direct_sids(data, nodes), ["P2", "B2"])

    def test_empty_set_main_node_not_needed_state_off(self):
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True}, NODES)
        chain, _ = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        self.write(system_tun={"enabled": True})
        self.assertIn(chain["id"], cm.needed(data, None))
        servers = {"P1": ("a.example", 443), "P2": ("b.example", 443), "P3": ("c.example", 443)}
        st = cm.leakguard_state(data, SETTING, servers, resolve=lambda h: ["9.9.9.9"], nodes=NODES)
        self.assertTrue(st["enabled"])
        self.assertEqual([p["sid"] for p in st["pool"]], ["P1"])              # the set, not every VLESS
        self.assertEqual([(r["kind"], r["sid"]) for r in st["direct"]], [("main", "P1")])
        # "probe": every candidate of the direct probe (all VLESS), the same shape and IPs as "pool"
        self.assertEqual(st["probe"], [{"sid": s, "host": servers[s][0], "port": 443, "ips": ["9.9.9.9"]}
                                       for s in ("P1", "P2", "P3")])
        off = cm.leakguard_state(data, dict(SETTING, enabled=False), servers, nodes=NODES)
        self.assertEqual(off["probe"], [])                                    # the option off: nothing is probed
        wanted = cm.leakguard_state(data, dict(SETTING, enabled=False), servers, resolve=lambda h: ["9.9.9.9"],
                                    nodes=NODES, probe=True, direct_xray="C:/b/xray-direct.exe")
        self.assertEqual(([p["sid"] for p in wanted["probe"]], wanted["enabled"], wanted["direct_xray"],
                          wanted["tun_name"]), (["P1", "P2", "P3"], False, "C:/b/xray-direct.exe", "v2s-system"))
        cm.direct_set_remove(data, "P1")
        self.assertNotIn(chain["id"], cm.needed(data, None))
        self.assertEqual(cm.system_tun_problem(data, NODES), cm.NO_DIRECT)
        st = cm.leakguard_state(data, SETTING, servers, resolve=lambda h: ["9.9.9.9"], nodes=NODES)
        self.assertEqual((st["enabled"], st["pool"], st["direct"]), (False, [], []))


class ProbeTest(unittest.TestCase):
    def test_probe_nodes_with_a_fake_prober(self):
        seen = []

        def prober(nodes, timeout):
            seen.append(([n["sid"] for n in nodes], timeout))
            return {"A": {"ok": True, "ms": 41.6, "error": ""}, "B": {"ok": False, "ms": None, "error": "таймаут"}}
        got = dp.probe_nodes([{"sid": "A", "url": "u"}, {"sid": "B", "url": "u"}, {"sid": "C", "url": "u"}, {}],
                             prober=prober, timeout=3)
        self.assertEqual(seen, [(["A", "B", "C"], 3.0)])
        self.assertEqual(got["A"], {"ok": True, "ms": 41, "error": ""})
        self.assertEqual(got["B"], {"ok": False, "ms": None, "error": "таймаут"})
        self.assertFalse(got["C"]["ok"])                              # the prober skipped it
        self.assertEqual(dp.probe_nodes([], prober=prober), {})

        def broken(nodes, timeout):
            raise RuntimeError("boom")
        got = dp.probe_nodes([{"sid": "A", "url": "u"}], prober=broken)
        self.assertEqual((got["A"]["ok"], got["A"]["error"]), (False, "проба не удалась: RuntimeError"))

    def test_env_outbound_config(self):
        env = dp.clean_env({"PATH": "x", "HTTPS_PROXY": "h", "http_proxy": "h", "ALL_PROXY": "a", "No_Proxy": "*"})
        self.assertEqual(env, {"PATH": "x"})
        ob = dp.outbound_of(VLESS.format(h="kz1.example"), "o", "192.168.1.199")
        self.assertEqual((ob["protocol"], ob["sendThrough"], ob["settings"]["address"]),
                         ("vless", "192.168.1.199", "kz1.example"))
        with self.assertRaises(ValueError):
            dp.outbound_of("socks5://c.example:1080", "o", "1.2.3.4")
        cfg = dp.build_config([(27001, ob), (27002, ob)])
        self.assertEqual([i["port"] for i in cfg["inbounds"]], [27001, 27002])
        self.assertEqual([o["tag"] for o in cfg["outbounds"]], ["o0", "o1", "block"])
        self.assertEqual(cfg["routing"]["rules"][1], {"type": "field", "inboundTag": ["i1"], "outboundTag": "o1"})
        self.assertTrue(all(o.get("sendThrough") == "192.168.1.199" for o in cfg["outbounds"][:2]))

    def test_request_through_a_dead_port(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        ok, ms, err = dp.http_204_via_socks(port, timeout=1.0)
        self.assertEqual((ok, ms), (False, None))
        self.assertTrue(err)

    def test_xray_prober_without_xray(self):
        """The real prober on a fake xray: one process per group with an environment without *_PROXY, a request per
        proxy through its own port, the config file (keys) removed, the process killed; a bad link / no adapter."""
        started, listeners = [], []

        class Proc:
            def __init__(self, args, **kw):
                started.append((args, kw))
                self.cfg = json.loads(Path(args[3]).read_text(encoding="utf-8"))
                self.dead = False
                for inb in self.cfg["inbounds"]:
                    s = socket.socket()
                    s.bind(("127.0.0.1", inb["port"]))
                    s.listen(8)
                    listeners.append(s)

            def poll(self):
                return 0 if self.dead else None

            def kill(self):
                self.dead = True

            def wait(self, timeout=None):
                return 0

        asked = []

        def request(port, timeout):
            asked.append(port)
            return (True, 77, "") if len(asked) % 2 else (False, None, "таймаут")
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "xray-direct.exe"
            exe.write_bytes(b"x")
            prober = dp.XrayDirectProber(xray=exe, send_through="192.168.1.199", popen=Proc, request=request)
            nodes = [{"sid": "A", "url": VLESS.format(h="a.example")}, {"sid": "B", "url": VLESS.format(h="b.example")},
                     {"sid": "S", "url": "socks5://c.example:1080"}]
            with mock.patch.dict("os.environ", {"HTTPS_PROXY": "http://127.0.0.1:1306"}):
                got = prober(nodes, 2.0)
            for s in listeners:
                s.close()
            self.assertEqual(len(started), 1)
            args, kw = started[0]
            self.assertEqual(args[:3], [str(exe), "run", "-c"])
            self.assertNotIn("HTTPS_PROXY", kw["env"])
            self.assertFalse(Path(args[3]).exists())                  # the config with the keys is gone
            self.assertEqual(len(asked), 2)
            self.assertEqual(sorted(r["ok"] for r in (got["A"], got["B"])), [False, True])
            self.assertEqual((got["S"]["ok"], got["S"]["error"]), (False, "не VLESS"))
            self.assertEqual(prober._procs, [])
            none = dp.XrayDirectProber(xray=exe, send_through="", popen=Proc, request=request)(nodes[:1], 1.0)
            self.assertEqual(none["A"], {"ok": False, "ms": None, "error": dp.NO_ADAPTER})
            gone = dp.XrayDirectProber(xray=Path(tmp) / "no.exe", send_through="1.2.3.4")(nodes[:1], 1.0)
            self.assertEqual(gone["A"]["error"], dp.NO_XRAY)


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = [1000.0]
        self.net = [("192.168.1.199", "192.168.1.1")]
        self.alive = {"A"}
        self.ctl = dp.Controller(prober=lambda nodes, t: {n["sid"]: {"ok": n["sid"] in self.alive, "ms": 9,
                                                                     "error": ""} for n in nodes},
                                 path=Path(self.tmp.name) / "state.json", request=Path(self.tmp.name) / "req",
                                 clock=lambda: self.now[0], network=lambda: self.net[0])
        self.nodes = [{"sid": "A", "url": "u"}, {"sid": "B", "url": "u"}]

    def poll(self):
        self.ctl._net_at = -1e9
        self.ctl.poll_network()
        for t in threading.enumerate():
            if t.name == "system-tun-net":
                t.join(5)

    def test_reasons(self):
        self.assertEqual(self.ctl.due(), "first")
        st = self.ctl.run(self.nodes, "first")
        self.assertEqual((st["asked"], st["alive"], st["net"], st["reason"]),
                         (2, 1, ["192.168.1.199", "192.168.1.1"], "first"))
        self.assertEqual(st["results"]["A"], {"ok": True, "ms": 9, "error": "", "at": 1000.0})
        self.assertEqual(dp.load_state(self.ctl.path)["alive"], 1)           # stored: no secrets, sids and results
        self.assertNotIn("url", json.dumps(dp.load_state(self.ctl.path)))
        self.poll()
        self.assertEqual(self.ctl.due(), "")
        self.now[0] += dp.PERIOD_S - 1
        self.assertEqual(self.ctl.due(), "")
        self.now[0] += 2
        self.assertEqual(self.ctl.due(), "period")                           # 30 min
        self.ctl.run(self.nodes, "period")
        self.assertEqual(self.ctl.due(), "")
        self.net[0] = ("192.168.1.199", "192.168.1.254")                     # another gateway
        self.poll()
        self.assertEqual(self.ctl.due(), "network")
        self.ctl.run(self.nodes, "network")
        self.net[0] = ("10.0.0.7", "192.168.1.254")                          # another physical IP
        self.poll()
        self.assertEqual(self.ctl.due(), "network")
        self.ctl.run(self.nodes, "network")
        self.net[0] = ("", "")                                               # no adapter: nothing to probe through
        self.poll()
        self.assertEqual(self.ctl.due(), "")
        self.assertTrue(dp.request_refresh(self.ctl.request))                # a button in another process
        self.assertEqual(self.ctl.due(), "manual")
        self.assertFalse(self.ctl.request.exists())
        self.ctl.run(self.nodes, "manual")
        self.assertEqual(self.ctl.due(), "")
        self.ctl.ask()
        self.assertEqual(self.ctl.due(), "manual")

    def test_nothing_alive_is_retried_sooner(self):
        self.alive = set()
        st = self.ctl.run(self.nodes, "first")
        self.assertEqual((st["alive"], st["asked"]), (0, 2))
        self.now[0] += dp.RETRY_EMPTY_S + 1
        self.assertEqual(self.ctl.due(), "period")
        self.assertEqual(self.ctl.state()["next"], 1000.0 + dp.RETRY_EMPTY_S)

    def test_background_run_one_at_a_time(self):
        gate, got = threading.Event(), []
        self.ctl.prober = lambda nodes, t: (gate.wait(5), {"A": {"ok": True, "ms": 1, "error": ""}})[1]
        self.assertTrue(self.ctl.start(self.nodes, "manual", got.append))
        self.assertTrue(self.ctl.running)
        self.assertTrue(self.ctl.state()["running"])
        self.assertEqual(self.ctl.due(), "")                                 # not while one runs
        self.assertFalse(self.ctl.start(self.nodes, "manual", got.append))
        self.assertEqual(self.ctl.run(self.nodes), {})
        gate.set()
        for t in threading.enumerate():
            if t.name == "system-tun-probe":
                t.join(5)
        self.assertFalse(self.ctl.running)
        self.assertEqual((len(got), got[0]["alive"]), (1, 1))


class HostProbeTest(core.HostTickTest):
    """gui.VlessApp: the first probe fills the set, only then the main node and the TUN come up; nothing alive -
    they stay down and the nodes keep the bindings of the option off."""

    test_off_nothing_happens = None
    test_on_makes_chain_rebinds_starts_tun_writes_state = None
    test_switch_off_stops_tun = None
    test_node_flag_restart = None

    def setUp(self):
        super().setUp()
        self.store["chains"] = cm.empty()                           # no direct set yet
        self.alive = {"P1"}
        self.ctl.prober = lambda nodes, t: (self.probed.append([n["sid"] for n in nodes]) or
                                            {n["sid"]: {"ok": n["sid"] in self.alive, "ms": 7, "error": ""}
                                             for n in nodes})
        dp.save_state({}, self.ctl.path)
        self.ctl._state = None
        self.logs = []
        type(self.app)._log = lambda self_, text: self.logs.append(text)

    def tick(self):
        self.app._system_tun_tick()
        self.wait()

    def test_first_probe_then_main_node(self):
        self.write(system_tun={"enabled": True, "port": 1888})
        self.tick()                                                  # the set is empty: the probe starts, no TUN yet
        self.assertEqual(self.probed, [["P1", "P2"]])                # only VLESS are asked
        self.mod.start.assert_not_called()
        self.assertEqual(cm.direct_set_sids(self.store["chains"]), ["P1"])
        chain = cm.system_tun_chain(self.store["chains"])
        self.assertEqual((chain["hops"][0]["ref"], chain["hops"][0]["pool"]), ("P1", ["P1"]))
        self.tick()                                                  # the set has a proxy: the main node + the TUN
        self.assertEqual(len(self.probed), 1)                        # not probed again
        on, direct = self.app._system_tun_direct()
        self.assertEqual((on, set(direct)), (True, {"P1"}))          # P2 does not work directly: into the TUN
        self.mod.start.assert_called_once()
        self.assertEqual(self.mod.start.call_args[0][0]["direct_domains"], ["a.example"])
        modes = {i.cfg["sid"]: i.restart_async.called for i in self.app.instances}
        self.assertEqual(modes, {"P1": False, "P2": True, "S1": True})   # P1: the main node rides it, already past the TUN
        state = self.mod.write_leakguard_state.call_args[0][0]
        self.assertTrue(state["enabled"])
        self.assertEqual([p["sid"] for p in state["pool"]], ["P1"])
        self.assertEqual([(r["kind"], r["sid"]) for r in state["direct"]], [("main", "P1")])
        self.assertTrue(any("живых 1 из 2" in x for x in self.logs))

    def test_nothing_alive_no_main_node_no_tun(self):
        self.alive = set()
        self.write(system_tun={"enabled": True, "port": 1888})
        self.tick()
        self.tick()
        self.assertEqual(len(self.probed), 1)
        self.assertIsNone(cm.system_tun_chain(self.store["chains"]))
        self.assertEqual(cm.direct_set_sids(self.store["chains"]), [])
        self.mod.start.assert_not_called()
        self.mod.stop.assert_not_called()
        self.assertEqual(self.app._system_tun_direct(), (False, frozenset()))
        self.assertFalse(any(i.restart_async.called for i in self.app.instances))    # as with the option off
        # runtime/system_tun.json all the same: off for LeakGuard, but with the probe candidates and xray-direct
        state = self.mod.write_leakguard_state.call_args[0][0]
        self.assertEqual((state["enabled"], state["pool"], state["direct"], state["tun_name"]),
                         (False, [], [], "v2s-system"))
        self.assertEqual(state["direct_xray"], str(Path("C:/fake/xray-direct.exe")))
        self.assertEqual(state["probe"], [{"sid": "P1", "host": "a.example", "port": 443, "ips": ["7.7.7.7"]},
                                          {"sid": "P2", "host": "b.example", "port": 443, "ips": ["7.7.7.7"]}])
        self.assertEqual(self.app._system_tun_problem, cm.NO_DIRECT)
        self.assertTrue(any(cm.NO_DIRECT in x for x in self.logs))

    def test_set_emptied_stops_the_tun(self):
        self.write(system_tun={"enabled": True, "port": 1888})
        self.tick()
        self.tick()
        self.mod.start.assert_called_once()
        cm.direct_set_remove(self.store["chains"], "P1")
        self.tick()
        self.mod.stop.assert_called()
        self.assertFalse(self.mod.write_leakguard_state.call_args[0][0]["enabled"])

    def test_reprobe_keeps_manual_and_follows_network(self):
        self.write(system_tun={"enabled": True, "port": 1888})
        self.tick()
        cm.direct_set_add(self.store["chains"], "P2")                # by hand: P2 is not alive
        self.assertTrue(self.app.system_tun_reprobe())               # the button
        self.wait()
        self.assertEqual(len(self.probed), 2)
        self.assertEqual(cm.direct_set_sids(self.store["chains"]), ["P1", "P2"])
        self.alive = {"P2"}
        self.ctl.network = lambda: ("10.9.9.9", "10.9.9.1")          # another network
        self.ctl._net_at = -1e9
        self.tick()                                                  # the poll thread sees it
        self.tick()                                                  # ... and the probe starts
        self.assertEqual(len(self.probed), 3)
        self.assertEqual(cm.direct_set_sids(self.store["chains"]), ["P2"])       # auto P1 left, manual P2 stays
        self.assertEqual([cm.direct_set_mode(self.store["chains"], "P2")], ["manual"])


# the host_web ops settings.system_tun_* - tests/test_host_web_system_tun.py


class FacadeTest(core.HostTickTest):
    """system_tun_direct (build/system_tun_direct_api.md): view / refresh / add / remove / candidates."""

    test_off_nothing_happens = None
    test_on_makes_chain_rebinds_starts_tun_writes_state = None
    test_switch_off_stops_tun = None
    test_node_flag_restart = None

    def test_facade(self):
        import system_tun_direct as std
        self.app.instances.append(self.inst("P3", "vless", 1084, "c.example"))
        v = std.view(self.app)
        self.assertEqual(sorted(v), ["alive", "checked", "error", "nodes", "probing", "warning"])
        self.assertEqual(v["nodes"][0], {"sid": "P1", "name": "P1", "host": "a.example", "port": 443,
                                         "mode": "auto", "ok": None, "ms": None, "checked": None})
        self.assertEqual((v["probing"], v["alive"], v["error"], v["warning"]), (False, 0, "", ""))
        self.assertRegex(v["checked"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual([c["sid"] for c in std.candidates(self.app)], ["P3"])
        v = std.add(self.app, "P3")
        self.assertEqual([(n["sid"], n["mode"]) for n in v["nodes"]][-1], ("P3", "manual"))
        with self.assertRaises(ValueError):
            std.add(self.app, "S1")
        self.ctl.prober = lambda nodes, t: {n["sid"]: {"ok": n["sid"] == "P1", "ms": 12 if n["sid"] == "P1" else None,
                                                         "error": ""} for n in nodes}
        self.assertTrue(std.refresh(self.app)["probing"])
        self.wait()
        v = std.view(self.app)
        self.assertEqual([(n["sid"], n["mode"], n["ok"], n["ms"]) for n in v["nodes"]],
                         [("P1", "auto", True, 12), ("P3", "manual", False, None)])     # auto P2 left, manual stays
        self.assertEqual((v["probing"], v["alive"], v["warning"]), (False, 1, cm.DIRECT_FEW))
        self.assertIsNotNone(v["nodes"][0]["checked"])
        std.remove(self.app, "P3")
        v = std.remove(self.app, "P1")
        self.assertEqual((v["nodes"], v["error"]), ([], cm.NO_DIRECT))
        with self.assertRaises(KeyError):
            std.remove(self.app, "P1")


class ConsoleButtonTest(unittest.TestCase):
    """The Tk window of the chains mod (withdrawn): "⟳ прямые" on the card of the main node."""

    def setUp(self):
        from tests import test_chains_mod as tcm
        import apps_model
        import chains_console
        tcm._tk_patches(self)
        sm.set_setting("language", "ru")
        apps_model.save(tcm.demo_apps())
        data = tcm.demo_chains()
        self.sid = next(n["sid"] for n in tcm.NODES if n.get("proto") == "vless")
        cm.apply_direct_probe(data, {self.sid: True}, tcm.NODES)
        data["chains"][0].update(service=cm.SERVICE_SYSTEM_TUN, port=1888)
        cm.save(data)
        self.main, self.other = [c["id"] for c in cm.load()["chains"]]
        self.app = chains_console.ChainsConsole(background=True, host=tcm.FakeHost(), watcher=tcm.FakeWatcher())
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = tcm.NODES
        self.app.render()

    def test_button_asks_the_host(self):
        a = self.app
        btn = a.widgets[f"direct_refresh:{self.main}"]
        self.assertEqual(btn.cget("text"), "⟳ прямые")
        self.assertNotIn(f"direct_refresh:{self.other}", a.widgets)          # only the main node
        said = []
        a.status = said.append
        probe = {"at": 1000.0, "asked": 5, "alive": 1, "error": "", "reason": "period",
                 "results": {self.sid: {"ok": True, "ms": 50, "error": "", "at": 1000.0}}}
        with mock.patch.object(dp, "request_refresh", return_value=True) as ask,                 mock.patch.object(dp, "load_state", return_value=probe):
            self.assertTrue(a.refresh_direct())                              # what the button calls
            tip = a.direct_tip()
            view = a.direct_view()
        ask.assert_called_once_with()
        self.assertIn("Проба узлов напрямую запрошена", said[0])
        self.assertIn("В наборе: 1 (вручную: 0)", tip)
        self.assertIn("живых 1 из 5", tip)
        self.assertIn(cm.DIRECT_FEW, tip)                                    # one alive: no reserve
        self.assertEqual((view["total"], view["items"][0]["sid"], view["probe"]["alive"]), (1, self.sid, 1))
        with mock.patch.object(dp, "request_refresh", return_value=False):
            self.assertFalse(a.refresh_direct())
        self.assertIn("Не удалось", said[-1])
        # the service set cannot be deleted from the favorites window
        self.assertFalse(a.delete_set(cm.direct_set(a.data)["id"], ask=lambda text: True))
        self.assertEqual(said[-1], cm.DIRECT_SET_LOCKED)


if __name__ == "__main__":
    unittest.main()
