"""Unit tests for System TUN managed modes (3xVLESS->AWG, 3xAWG->AWG, 2xAWG->2xAWG),
settings_manager normalization/validation, chains_model selection/degradation/slots/leakguard,
PrivateAWG pre-resolution (DNS deadlock guard), and host_web/settings.py IPC facade.

Uses temporary settings files and fake processes: no live settings.json, no live instances.json,
no network calls, no real xray/mihomo/TUN processes.
"""

from __future__ import annotations

import base64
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
from vless2socks import amneziawg, chain_awg  # noqa: E402
from vless2socks.url import AmneziaWGServer  # noqa: E402


def _node(sid: str, proto: str, host: str = "", *, running: bool = False, port: int = 1080,
          name: str = "", server: str = "", url: str = "") -> dict:
    row = {"sid": sid, "name": name or sid, "proto": proto, "running": running, "port": port}
    if host:
        row["host"] = host
    if server:
        row["server"] = server
    if url:
        row["url"] = url
    return row


def _awg_url(host: str, port: int = 51830) -> str:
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


class SettingsManagerModesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sf = Path(self.tmp.name) / "settings.json"
        self._orig_sf = sm.SETTINGS_FILE
        sm.SETTINGS_FILE = self.sf
        sm._cache = None
        self.addCleanup(self._restore_sf)

    def _restore_sf(self):
        sm.SETTINGS_FILE = self._orig_sf
        sm._cache = None

    def test_defaults_and_normalize(self):
        self.assertEqual(sm.DEFAULT_SYSTEM_TUN_MODE, "manual")
        self.assertEqual(
            sm.SYSTEM_TUN_MODES,
            ("manual", "triple_vless_awg", "triple_awg_awg", "dual_awg_dual_awg"),
        )
        d = sm.normalize_system_tun(None)
        self.assertEqual(d["mode"], "manual")
        self.assertEqual(d["entry_sets"], [])
        self.assertEqual(d["exit_sets"], [])
        self.assertEqual(d["mode2"], "manual")
        self.assertEqual(d["entry_sets2"], [])
        self.assertEqual(d["exit_sets2"], [])

        cleaned = sm.normalize_system_tun({
            "mode": "TRIPLE_AWG_AWG ",
            "entry_sets": [" set-1 ", "", "set-2", "set-1", 123, None],
            "exit_sets": ("set-9", "set-9", "  "),
            "mode2": "bogus_mode",
            "entry_sets2": "not-a-list",
            "exit_sets2": ["all:amneziawg", " all:amneziawg "],
        })
        self.assertEqual(cleaned["mode"], "triple_awg_awg")
        self.assertEqual(cleaned["entry_sets"], ["set-1", "set-2"])
        self.assertEqual(cleaned["exit_sets"], ["set-9"])
        self.assertEqual(cleaned["mode2"], "manual")
        self.assertEqual(cleaned["entry_sets2"], [])
        self.assertEqual(cleaned["exit_sets2"], ["all:amneziawg"])

    def test_set_system_tun_modes_and_validation(self):
        saved = sm.set_system_tun(
            mode="triple_vless_awg",
            entry_sets=[" set-1 ", "set-2", "set-1", ""],
            exit_sets=["set-3"],
            main2_enabled=True,
            mode2="dual_awg_dual_awg",
            entry_sets2=["set-4"],
            exit_sets2=["set-5", "set-5"],
        )
        self.assertEqual(saved["mode"], "triple_vless_awg")
        self.assertEqual(saved["entry_sets"], ["set-1", "set-2"])
        self.assertEqual(saved["exit_sets"], ["set-3"])
        self.assertEqual(saved["mode2"], "dual_awg_dual_awg")
        self.assertEqual(saved["entry_sets2"], ["set-4"])
        self.assertEqual(saved["exit_sets2"], ["set-5"])
        # Re-read from disk
        sm._cache = None
        reloaded = sm.get_system_tun()
        self.assertEqual(reloaded, saved)

        for kwargs in (
            {"mode": "invalid"},
            {"mode": 123},
            {"mode2": "unknown"},
            {"entry_sets": "set-1"},
            {"exit_sets": [1, 2]},
            {"entry_sets2": {"a": 1}},
            {"exit_sets2": ["ok", None]},
        ):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {kwargs}"):
                sm.set_system_tun(**kwargs)


class ChainsModelModesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sf = Path(self.tmp.name) / "settings.json"
        self._orig_sf = sm.SETTINGS_FILE
        sm.SETTINGS_FILE = self.sf
        sm._cache = None
        self.addCleanup(self._restore_sf)

    def _restore_sf(self):
        sm.SETTINGS_FILE = self._orig_sf
        sm._cache = None

    def test_node_host_extraction(self):
        self.assertEqual(cm._node_host({"host": "KZ1.Un1.Pro:443"}), "kz1.un1.pro")
        self.assertEqual(cm._node_host({"server": "[2001:db8::1]:443"}), "2001:db8::1")
        self.assertEqual(cm._node_host({"url": "vless://id@DE2.Example.COM:8443?type=tcp#x"}), "de2.example.com")
        self.assertEqual(cm._node_host({"url": _awg_url("FI1.Un1Corp.Work", 51820)}), "fi1.un1corp.work")
        self.assertEqual(cm._node_host({"sid": "P1"}), "")
        self.assertEqual(cm._node_host(None), "")

    def test_pick_distinct_sids_dedup_host_running_keep_and_degrade(self):
        nodes = [
            _node("A1", "amneziawg", "h1.example", running=False),
            _node("A2", "amneziawg", "h1.example", running=True),
            _node("A3", "amneziawg", "h2.example", running=False),
            _node("A4", "amneziawg", "h3.example", running=True),
            _node("A5", "amneziawg", "h2.example", running=True),
        ]
        # Running prioritized, distinct hosts first -> A2 (h1), A4 (h3), A5 (h2)
        picked = cm._pick_distinct_sids(["A1", "A2", "A3", "A4", "A5"], 3, nodes)
        self.assertEqual(picked, ["A2", "A4", "A5"])

        # Keep preserves existing valid ref even if stopped (no churn)
        picked_keep = cm._pick_distinct_sids(["A1", "A2", "A3", "A4", "A5"], 3, nodes, keep=["A3"])
        self.assertEqual(picked_keep[0], "A3")
        self.assertEqual(set(picked_keep), {"A3", "A2", "A4"})

        # Fewer distinct hosts than count -> Pass 2 fills remaining distinct sids
        same_host_nodes = [
            _node("B1", "amneziawg", "same.example", running=True),
            _node("B2", "amneziawg", "same.example", running=False),
            _node("B3", "amneziawg", "other.example", running=False),
        ]
        picked_pass2 = cm._pick_distinct_sids(["B1", "B2", "B3"], 3, same_host_nodes)
        self.assertEqual(picked_pass2, ["B1", "B3", "B2"])

        # Graceful degradation when fewer nodes than count
        picked_short = cm._pick_distinct_sids(["B1", "B3"], 3, same_host_nodes)
        self.assertEqual(picked_short, ["B1", "B3"])

        # exclude_sids and exclude_hosts
        picked_ex = cm._pick_distinct_sids(
            ["A1", "A2", "A3", "A4", "A5"], 2, nodes, exclude_sids=["A2"], exclude_hosts=["h1.example"]
        )
        self.assertEqual(picked_ex, ["A4", "A5"])

    def test_manual_mode_unchanged(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=True, port=1081),
            _node("V2", "vless", "v2.example", running=False, port=1082),
        ]
        data = cm.empty()
        cm.apply_direct_probe(data, {"V1": True, "V2": True}, nodes)
        chain, changed = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, mode="manual")
        self.assertTrue(changed)
        self.assertEqual(len(chain["hops"]), 1)
        self.assertEqual(chain["hops"][0]["ref"], "V1")
        self.assertFalse(cm.apply_system_tun_mode(data, chain, nodes, mode="manual"))
        self.assertEqual(len(chain["hops"]), 1)

    def test_triple_vless_awg_direct_priority_and_fallback(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=False, port=1081),
            _node("V2", "vless", "v2.example", running=True, port=1082),
            _node("V3", "vless", "v3.example", running=True, port=1083),
            _node("V4", "vless", "v4.example", running=True, port=1084),
            _node("A1", "amneziawg", "a1.example", running=False, port=1091),
            _node("A2", "amneziawg", "a2.example", running=True, port=1092),
        ]
        data = cm.empty()
        # Only V1 is in direct_set (< 3) -> V1 MUST be prioritized, plus 2 fallback VLESS from nodes
        cm.apply_direct_probe(data, {"V1": True}, nodes)
        sm.set_system_tun(enabled=True, mode="triple_vless_awg")
        chain, changed = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True)
        self.assertTrue(changed)
        self.assertEqual(len(chain["hops"]), 2)
        h0, h1 = chain["hops"]
        self.assertEqual(h0["type"], "vless")
        self.assertEqual(h0["ref"], "V1")  # direct_set prioritized even though stopped
        self.assertEqual(len(cm.hop_parallel_nodes(h0)), 2)
        self.assertEqual(len(set([h0["ref"]] + cm.hop_parallel_nodes(h0))), 3)
        # No sets bound on hop0 because direct_set < 3, so sync_sets must NOT strip fallback VLESS from pool!
        self.assertEqual(cm.hop_sets(h0), [])
        pool_before = list(h0["pool"])
        self.assertEqual(set(pool_before), {"V1", "V2", "V3", "V4"})
        cm.sync_sets(data, nodes)
        self.assertEqual(h0["pool"], pool_before)

        # Hop 1 is reserved AWG exit
        self.assertEqual(h1["type"], "amneziawg")
        self.assertTrue(h1["reserve"])
        self.assertTrue(h1["auto"])
        self.assertEqual(h1["ref"], "A2")  # running AWG prioritized
        self.assertEqual(cm.hop_parallel_nodes(h1), [])
        self.assertEqual(chain["node_hop"], 0)
        self.assertFalse(chain["exit_node"])

        # When direct_set has >= 3 VLESS, all 3 come from direct_set; managed hop keeps sets=[] to avoid sync_sets ping-pong
        data2 = cm.empty()
        cm.apply_direct_probe(data2, {"V1": True, "V2": True, "V3": True}, nodes)
        chain2, _ = cm.ensure_system_tun_chain(data2, nodes, port=1888, enabled=True, mode="triple_vless_awg")
        h0_2 = chain2["hops"][0]
        self.assertEqual(set([h0_2["ref"]] + cm.hop_parallel_nodes(h0_2)), {"V1", "V2", "V3"})
        self.assertEqual(cm.hop_sets(h0_2), [])

    def test_triple_awg_awg_without_vless_direct_set(self):
        nodes = [
            _node("A1", "amneziawg", "h1.example", running=True, port=1091),
            _node("A2", "amneziawg", "h2.example", running=True, port=1092),
            _node("A3", "amneziawg", "h3.example", running=False, port=1093),
            _node("A4", "amneziawg", "h4.example", running=False, port=1094),
            _node("A5", "amneziawg", "h1.example", running=False, port=1095),
        ]
        data = cm.empty()  # NO VLESS, NO direct_set!
        sm.set_system_tun(enabled=True, mode="triple_awg_awg")
        chain, changed = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True)
        self.assertTrue(changed)
        self.assertIsNotNone(chain)
        self.assertEqual(len(chain["hops"]), 2)
        h0, h1 = chain["hops"]
        entries = [h0["ref"]] + cm.hop_parallel_nodes(h0)
        self.assertEqual(len(entries), 3)
        self.assertEqual(h0["type"], "amneziawg")
        self.assertEqual(h1["type"], "amneziawg")
        self.assertTrue(h1["reserve"])
        # Exit must not collide with entries or entry hosts (h4.example is free!)
        self.assertNotIn(h1["ref"], entries)
        entry_hosts = {cm._node_host(cm._node(nodes, s)) for s in entries}
        self.assertEqual(len(entry_hosts), 3)
        self.assertNotIn(cm._node_host(cm._node(nodes, h1["ref"])), entry_hosts)
        self.assertEqual(h1["ref"], "A4")

        # Idempotent second call
        self.assertFalse(cm.apply_system_tun_mode(data, chain, nodes))

        # system_tun_problem -> "" both WITH nodes and WITHOUT nodes (as called by needed())
        self.assertEqual(cm.system_tun_problem(data, nodes, slot=1), "")
        self.assertEqual(cm.system_tun_problem(data, (), slot=1), "")
        self.assertIn(chain["id"], cm.needed(data, None))

        # system_tun_direct_sids includes all 3 AWG entries (+ entry pool) and NOT reserved exit A4
        direct = cm.system_tun_direct_sids(data, nodes)
        for sid in entries:
            self.assertIn(sid, direct)
        self.assertNotIn("A4", direct)

    def test_dual_awg_dual_awg_and_reserves(self):
        nodes = [
            _node("A1", "amneziawg", "h1.example", running=True, port=1091),
            _node("A2", "amneziawg", "h2.example", running=True, port=1092),
            _node("A3", "amneziawg", "h3.example", running=False, port=1093),
            _node("A4", "amneziawg", "h4.example", running=False, port=1094),
        ]
        data = cm.empty()
        sm.set_system_tun(enabled=True, mode="dual_awg_dual_awg")
        chain, changed = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True)
        self.assertTrue(changed)
        h0, h1 = chain["hops"]
        entries = [h0["ref"]] + cm.hop_parallel_nodes(h0)
        exits = [h1["ref"]] + cm.hop_parallel_nodes(h1)
        self.assertEqual(len(entries), 2)
        self.assertEqual(len(exits), 2)
        self.assertEqual(set(entries) & set(exits), set())
        self.assertEqual(set(entries) | set(exits), {"A1", "A2", "A3", "A4"})
        self.assertTrue(h1["reserve"])
        # Both exits are in reserve_pool and reserved_sids
        rpool = cm.reserve_pool(h1)
        for ex in exits:
            self.assertIn(ex, rpool)
        rsids = cm.reserved_sids(data, nodes)
        for ex in exits:
            self.assertEqual(rsids.get(ex), chain["id"])

    def test_graceful_degradation_and_insufficient_nodes(self):
        # 3 AWG in triple_awg_awg -> 2 entries + 1 exit
        nodes3 = [_node(f"A{i}", "amneziawg", f"h{i}.example", port=1090 + i) for i in range(1, 4)]
        data = cm.empty()
        sm.set_system_tun(enabled=True, mode="triple_awg_awg")
        ch, _ = cm.ensure_system_tun_chain(data, nodes3, port=1888, enabled=True)
        self.assertEqual(len([ch["hops"][0]["ref"]] + cm.hop_parallel_nodes(ch["hops"][0])), 2)
        self.assertEqual(len([ch["hops"][1]["ref"]] + cm.hop_parallel_nodes(ch["hops"][1])), 1)
        self.assertNotIn(ch["hops"][1]["ref"], [ch["hops"][0]["ref"]] + cm.hop_parallel_nodes(ch["hops"][0]))

        # 2 AWG in dual_awg_dual_awg -> 1 entry + 1 exit
        nodes2 = nodes3[:2]
        data2 = cm.empty()
        sm.set_system_tun(enabled=True, mode="dual_awg_dual_awg")
        ch2, _ = cm.ensure_system_tun_chain(data2, nodes2, port=1888, enabled=True)
        self.assertEqual(len([ch2["hops"][0]["ref"]] + cm.hop_parallel_nodes(ch2["hops"][0])), 1)
        self.assertEqual(len([ch2["hops"][1]["ref"]] + cm.hop_parallel_nodes(ch2["hops"][1])), 1)
        self.assertNotEqual(ch2["hops"][0]["ref"], ch2["hops"][1]["ref"])

        # Only 1 AWG -> apply_system_tun_mode must NOT break existing hops, returns False; problem reported
        nodes1 = nodes3[:1]
        hops_before = json.dumps(ch["hops"], sort_keys=True)
        self.assertFalse(cm.apply_system_tun_mode(data, ch, nodes1, mode="triple_awg_awg"))
        self.assertEqual(json.dumps(ch["hops"], sort_keys=True), hops_before)
        prob = cm.system_tun_problem(data, nodes1, slot=1)
        self.assertIn("2 узла AWG", prob)

    def test_entry_and_exit_sets_and_partial_overlap(self):
        nodes = [
            _node("A1", "amneziawg", "h1.example", running=True, port=1091),
            _node("A2", "amneziawg", "h2.example", running=True, port=1092),
            _node("A3", "amneziawg", "h3.example", running=True, port=1093),
            _node("A4", "amneziawg", "h4.example", running=True, port=1094),
        ]
        data = cm.empty()
        s_en = cm.new_set(data, "AWG-Entry", "amneziawg")
        s_en["proxies"] = ["A1", "A2"]
        s_ex = cm.new_set(data, "AWG-Exit", "amneziawg")
        s_ex["proxies"] = ["A2"]  # overlaps with s_en: entry must NOT starve A2!
        sm.set_system_tun(enabled=True, mode="triple_awg_awg", entry_sets=[s_en["id"]], exit_sets=[s_ex["id"]])
        ch, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True)
        h0, h1 = ch["hops"]
        self.assertEqual(h0["ref"], "A1")
        self.assertEqual(cm.hop_parallel_nodes(h0), [])
        self.assertEqual(cm.hop_sets(h0), [])
        self.assertEqual(h1["ref"], "A2")
        self.assertEqual(cm.hop_sets(h1), [])
        self.assertEqual(h1["pool"], ["A2"])

    def test_slot1_and_slot2_independent_and_deprioritized(self):
        nodes = [
            _node("A1", "amneziawg", "h1.example", running=True, port=1091),
            _node("A2", "amneziawg", "h2.example", running=True, port=1092),
            _node("A3", "amneziawg", "h3.example", running=True, port=1093),
            _node("A4", "amneziawg", "h4.example", running=True, port=1094),
            _node("A5", "amneziawg", "h5.example", running=True, port=1095),
            _node("A6", "amneziawg", "h6.example", running=True, port=1096),
        ]
        data = cm.empty()
        sm.set_system_tun(
            enabled=True, port=1888, mode="triple_awg_awg",
            main2_enabled=True, port2=1889, mode2="dual_awg_dual_awg",
        )
        c1, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, slot=1)
        c2, _ = cm.ensure_system_tun_chain(data, nodes, port=1889, enabled=True, slot=2)
        self.assertEqual(cm.main_slot(c1), 1)
        self.assertEqual(cm.main_slot(c2), 2)
        # Slot 1 has 3 entries + 1 exit; Slot 2 has 2 entries + 2 exits
        self.assertEqual(len([c1["hops"][0]["ref"]] + cm.hop_parallel_nodes(c1["hops"][0])), 3)
        self.assertEqual(len([c1["hops"][1]["ref"]] + cm.hop_parallel_nodes(c1["hops"][1])), 1)
        self.assertEqual(len([c2["hops"][0]["ref"]] + cm.hop_parallel_nodes(c2["hops"][0])), 2)
        self.assertEqual(len([c2["hops"][1]["ref"]] + cm.hop_parallel_nodes(c2["hops"][1])), 2)
        # Slot 2 deprioritizes slot 1's hop[0].ref and hop[1].ref
        self.assertNotEqual(c2["hops"][0]["ref"], c1["hops"][0]["ref"])
        self.assertNotEqual(c2["hops"][1]["ref"], c1["hops"][1]["ref"])
        # Order: slot 1 at index 0, slot 2 at index 1
        self.assertIs(data["chains"][0], c1)
        self.assertIs(data["chains"][1], c2)

    def test_parallel_problem_allows_managed_main_when_parallel_nodes_off(self):
        nodes = [_node(f"A{i}", "amneziawg", f"h{i}.example", port=1090 + i) for i in range(1, 5)]
        data = cm.empty()
        sm.set_setting(cm.PARALLEL_NODES_KEY, False)
        sm.set_system_tun(enabled=True, mode="triple_awg_awg")
        c_main, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True)
        # Managed main node is allowed even with parallel_nodes=False
        self.assertEqual(cm.parallel_problem(c_main, 0), "")
        self.assertEqual(cm.parallel_problem(c_main, 1), "")
        self.assertEqual(cm.parallel_problem(c_main, 0, enabled=False), "")

        # Manual main node and regular chain still respect parallel_nodes=False
        sm.set_system_tun(mode="manual")
        self.assertEqual(cm.parallel_problem(c_main, 0), cm.PAR_OFF)
        c_plain = cm.new_chain(data, [cm.hop("proxy", "A1")], name="Plain")
        self.assertEqual(cm.parallel_problem(c_plain, 0), cm.PAR_OFF)

    def test_leakguard_state_includes_proto(self):
        nodes = [
            _node("A1", "amneziawg", "a1.example", running=True, port=1091),
            _node("A2", "amneziawg", "a2.example", running=True, port=1092),
            _node("A3", "amneziawg", "a3.example", running=True, port=1093),
            _node("A4", "amneziawg", "a4.example", running=True, port=1094),
            _node("V1", "vless", "v1.example", running=True, port=1081),
        ]
        data = cm.empty()
        setting = sm.set_system_tun(enabled=True, port=1888, mode="triple_awg_awg")
        cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True)
        servers = {
            "A1": ("a1.example", 51820), "A2": ("a2.example", 51820),
            "A3": ("a3.example", 51820), "A4": ("a4.example", 51820),
            "V1": ("v1.example", 443),
        }
        st = cm.leakguard_state(
            data, setting, servers, resolve=lambda h: ["198.51.100.1"], nodes=nodes, node_flags=["V1"]
        )
        self.assertTrue(st["enabled"])
        self.assertEqual(st["current"]["proto"], "amneziawg")
        self.assertEqual({p["sid"] for p in st["pool"]}, {"A1", "A2", "A3"})
        self.assertTrue(all(p["proto"] == "amneziawg" for p in st["pool"]))
        direct_by_sid = {r["sid"]: r for r in st["direct"]}
        self.assertEqual(direct_by_sid["A1"]["proto"], "amneziawg")
        self.assertEqual(direct_by_sid["V1"]["proto"], "vless")

    def test_system_tun_mode_info_matrix(self):
        data = cm.empty()
        # 2 VLESS + 3 AWG
        nodes = [
            _node("V1", "vless", "v1.example", running=True, port=1081),
            _node("V2", "vless", "v2.example", running=False, port=1082),
            _node("A1", "amneziawg", "a1.example", running=True, port=1091),
            _node("A2", "amneziawg", "a2.example", running=False, port=1092),
            _node("A3", "amneziawg", "a3.example", running=True, port=1093),
        ]
        st = sm.normalize_system_tun({"enabled": True, "mode": "triple_awg_awg"})
        cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, mode="triple_awg_awg")
        info = cm.system_tun_mode_info(data, nodes, st, slot=1)
        self.assertEqual(info["mode"], "triple_awg_awg")
        self.assertEqual(info["vless_count"], 2)
        self.assertEqual(info["awg_count"], 3)
        self.assertEqual(info["modes"]["manual"], {"ready": True, "degraded": False, "note": ""})
        self.assertTrue(info["modes"]["triple_vless_awg"]["ready"])
        self.assertTrue(info["modes"]["triple_vless_awg"]["degraded"])
        self.assertIn("2 из 3", info["modes"]["triple_vless_awg"]["note"])
        self.assertTrue(info["modes"]["triple_awg_awg"]["ready"])
        self.assertTrue(info["modes"]["triple_awg_awg"]["degraded"])
        self.assertIn("2 из 3", info["modes"]["triple_awg_awg"]["note"])
        self.assertTrue(info["modes"]["dual_awg_dual_awg"]["ready"])
        self.assertTrue(info["modes"]["dual_awg_dual_awg"]["degraded"])
        self.assertIn("1 из 2", info["modes"]["dual_awg_dual_awg"]["note"])
        self.assertEqual(len(info["entries"]), 2)
        self.assertEqual(len(info["exits"]), 1)
        self.assertTrue(info["warning"])
        self.assertEqual(info["entries"][0]["proto"], "amneziawg")

        # 1 AWG -> AWG modes not ready
        nodes_one = [nodes[0], nodes[2]]
        info1 = cm.system_tun_mode_info(data, nodes_one, st, slot=1)
        self.assertFalse(info1["modes"]["triple_awg_awg"]["ready"])
        self.assertFalse(info1["modes"]["dual_awg_dual_awg"]["ready"])
        self.assertTrue(info1["modes"]["triple_vless_awg"]["ready"])
        self.assertTrue(info1["modes"]["triple_vless_awg"]["degraded"])

        # 4 AWG -> triple_awg_awg and dual_awg_dual_awg full (not degraded), no warning
        nodes4 = nodes + [_node("A4", "amneziawg", "a4.example", running=True, port=1094)]
        info4 = cm.system_tun_mode_info(data, nodes4, st, slot=1)
        self.assertEqual(info4["modes"]["triple_awg_awg"], {"ready": True, "degraded": False, "note": ""})
        self.assertEqual(info4["modes"]["dual_awg_dual_awg"], {"ready": True, "degraded": False, "note": ""})
        self.assertEqual(info4["warning"], "")


class PrivateAWGPreResolveTest(unittest.TestCase):
    def test_launch_preresolves_domain_and_writes_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            chain_dir = Path(tmp)
            fake_exe = chain_dir / "mihomo.exe"
            fake_exe.write_bytes(b"")
            captured = {}

            def fake_popen(cmd, **kwargs):
                cfg_path = Path(cmd[cmd.index("-f") + 1])
                captured["cfg"] = json.loads(cfg_path.read_text(encoding="utf-8"))
                proc = mock.Mock()
                proc.pid = 42424
                proc.poll.return_value = None
                return proc

            url = _awg_url("fi2.un1corp.work", 51830)
            pawg = chain_awg.PrivateAWG(chain_dir, "2-0", exe=fake_exe, popen=fake_popen, port_open=lambda p: True)
            with mock.patch.object(amneziawg, "_resolve_server_ipv4", return_value=["185.10.0.2", "185.10.0.3"]) as res:
                port = pawg.launch(url, via_port=2001, port=15555)
            self.assertEqual(port, 15555)
            res.assert_called_once_with("fi2.un1corp.work")
            cfg = captured["cfg"]
            self.assertEqual(cfg.get("hosts"), {"fi2.un1corp.work": ["185.10.0.2", "185.10.0.3"]})
            self.assertTrue(cfg["dns"]["use-hosts"])
            pawg.stop()

    def test_launch_ip_literal_skips_preresolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            chain_dir = Path(tmp)
            fake_exe = chain_dir / "mihomo.exe"
            fake_exe.write_bytes(b"")
            captured = {}

            def fake_popen(cmd, **kwargs):
                cfg_path = Path(cmd[cmd.index("-f") + 1])
                captured["cfg"] = json.loads(cfg_path.read_text(encoding="utf-8"))
                proc = mock.Mock()
                proc.pid = 42425
                proc.poll.return_value = None
                return proc

            url = _awg_url("198.51.100.77", 51830)
            pawg = chain_awg.PrivateAWG(chain_dir, "2-1", exe=fake_exe, popen=fake_popen, port_open=lambda p: True)
            with mock.patch.object(amneziawg, "_resolve_server_ipv4") as res:
                pawg.launch(url, via_port=2001, port=15556)
            res.assert_not_called()
            self.assertNotIn("hosts", captured["cfg"])
            pawg.stop()


class HostWebSystemTunModesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sf = Path(self.tmp.name) / "settings.json"
        self._orig_sf = sm.SETTINGS_FILE
        sm.SETTINGS_FILE = self.sf
        sm._cache = None
        self.addCleanup(self._restore_sf)

    def _restore_sf(self):
        sm.SETTINGS_FILE = self._orig_sf
        sm._cache = None

    def test_host_web_system_tun_set_modes_slots_1_and_2(self):
        import host_web
        from host_web import settings as hs

        for key in ("main2_enabled", "port2", "tun_slot", "chains_slot",
                    "mode", "entry_sets", "exit_sets", "mode2", "entry_sets2", "exit_sets2"):
            self.assertIn(key, hs.SYSTEM_TUN_FIELDS)

        nodes = [
            _node(f"A{i}", "amneziawg", f"a{i}.example", running=True, port=1090 + i)
            for i in range(1, 7)
        ]
        app = mock.Mock()
        app.logs = []
        app._log = lambda msg, *a, **k: app.logs.append(msg)
        app._system_tun_tick = mock.Mock()
        app._system_tun_notify_mods = mock.Mock()

        empty_view = {"nodes": [], "probing": False, "checked": None, "alive": 0, "warning": "", "error": ""}
        with mock.patch.object(hs, "port_free", lambda _app, p: True), \
                mock.patch.object(hs, "_tun_nodes", lambda _app: nodes), \
                mock.patch.object(hs, "direct_view", lambda _app: dict(empty_view)), \
                mock.patch("system_tun_direct.prober_of", return_value=None), \
                mock.patch("system_tun_direct.candidates", return_value=[]):
            res = host_web.call(app, "settings.system_tun_set", {
                "values": {
                    "enabled": True,
                    "port": 1888,
                    "mode": "triple_awg_awg",
                    "main2_enabled": True,
                    "port2": 1889,
                    "tun_slot": 2,
                    "chains_slot": 1,
                    "mode2": "dual_awg_dual_awg",
                }
            })

        self.assertEqual(res["mode"], "triple_awg_awg")
        self.assertEqual(res["mode2"], "dual_awg_dual_awg")
        self.assertEqual(res["state"], "on")
        self.assertEqual(res["problem"], "")
        self.assertEqual(res["mode_info"]["mode"], "triple_awg_awg")
        self.assertEqual(res["mode_info2"]["mode"], "dual_awg_dual_awg")
        self.assertEqual(len(res["mode_info"]["entries"]), 3)
        self.assertEqual(len(res["mode_info"]["exits"]), 1)
        self.assertEqual(len(res["mode_info2"]["entries"]), 2)
        self.assertEqual(len(res["mode_info2"]["exits"]), 2)

        data = cm.load()
        c1 = cm.system_tun_chain(data, slot=1)
        c2 = cm.system_tun_chain(data, slot=2)
        self.assertIsNotNone(c1)
        self.assertIsNotNone(c2)
        self.assertEqual(c1["port"], 1888)
        self.assertEqual(c2["port"], 1889)


class ReserveModesTest(unittest.TestCase):
    def test_reserve_slots_1_and_2_modes_deprioritize_main_and_preserve_reserve_settings(self):
        nodes = [
            _node(f"A{i}", "amneziawg", f"a{i}.example", running=True, port=2000 + i)
            for i in range(1, 14)
        ] + [
            _node(f"V{i}", "vless", f"v{i}.example", running=True, port=2100 + i)
            for i in range(1, 7)
        ]
        data = cm.empty()
        c1, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, slot=1, mode="triple_awg_awg")
        c2, _ = cm.ensure_system_tun_chain(data, nodes, port=1889, enabled=True, slot=2, mode="dual_awg_dual_awg")
        self.assertIsNotNone(c1)
        self.assertIsNotNone(c2)
        c1_all = {c1["hops"][0]["ref"]} | set(c1["hops"][0].get("parallel") or []) | {c1["hops"][1]["ref"]}
        c2_all = {c2["hops"][0]["ref"]} | set(c2["hops"][0].get("parallel") or []) | {c2["hops"][1]["ref"]} | set(c2["hops"][1].get("parallel") or [])
        self.assertTrue(c1_all.isdisjoint(c2_all))

        r1, changed1 = cm.ensure_reserve_chain(data, nodes, enabled=True, slot=1, mode="triple_vless_awg")
        self.assertTrue(changed1)
        self.assertIsNotNone(r1)
        self.assertEqual(len(r1["hops"]), 2)
        self.assertEqual(r1["hops"][0]["type"], "vless")
        self.assertEqual(len(r1["hops"][0].get("parallel") or []), 2)
        self.assertEqual(r1["hops"][1]["type"], "amneziawg")
        self.assertTrue(r1["hops"][1].get("reserve"))
        self.assertNotIn(r1["hops"][1]["ref"], c1_all | c2_all)

        r2, changed2 = cm.ensure_reserve_chain(data, nodes, enabled=True, slot=2, mode="dual_awg_dual_awg")
        self.assertTrue(changed2)
        self.assertIsNotNone(r2)
        self.assertEqual(len(r2["hops"]), 2)
        self.assertEqual(r2["hops"][0]["type"], "amneziawg")
        self.assertEqual(len(r2["hops"][0].get("parallel") or []), 1)
        self.assertEqual(r2["hops"][1]["type"], "amneziawg")
        self.assertTrue(r2["hops"][1].get("reserve"))
        self.assertEqual(len(r2["hops"][1].get("parallel") or []), 1)
        r2_all = {r2["hops"][0]["ref"]} | set(r2["hops"][0].get("parallel") or []) | {r2["hops"][1]["ref"]} | set(r2["hops"][1].get("parallel") or [])
        self.assertTrue(r2_all.isdisjoint(c1_all | c2_all | {r1["hops"][1]["ref"]}))

        info1 = cm.reserve_mode_info(data, nodes, slot=1, mode="triple_vless_awg")
        info2 = cm.reserve_mode_info(data, nodes, slot=2, mode="dual_awg_dual_awg")
        self.assertEqual(len(info1["entries"]), 3)
        self.assertEqual(len(info1["exits"]), 1)
        self.assertEqual(len(info2["entries"]), 2)
        self.assertEqual(len(info2["exits"]), 2)

        # reserve_settings() keeps its exact 3-key shape for backward compatibility
        get = lambda k, d=None: {"reserve2": {"enabled": True, "default_all": False, "mode": "dual_awg_dual_awg"}}.get(k, d)
        self.assertEqual(cm.reserve_settings(2, get), {"enabled": True, "stored": True, "default_all": False})
        self.assertEqual(cm.reserve_mode(2, get), "dual_awg_dual_awg")

    def test_shared_4key_awg_exit_set_no_greedy_reservation_and_no_sync_pingpong(self):
        # Reproduces live production scenario: set-14 has 4 AWG keys shared by Main 1 (1 exit), Reserve 1 (1 exit),
        # and Reserve 2 (2 exits in dual_awg_dual_awg), while set-13 has 8 AWG keys shared by Main 2 (exit) and
        # Reserve 2 (entries). None of them may monopolize the whole set or ping-pong with sync_sets.
        nodes = (
            [_node(f"V{i}", "vless", f"v{i}.example", running=True, port=2200 + i) for i in range(1, 7)]
            + [_node(f"E{i}", "amneziawg", f"e{i}.example", running=True, port=2300 + i) for i in range(1, 9)]
            + [_node(f"X{i}", "amneziawg", f"x{i}.example", running=True, port=2400 + i) for i in range(1, 5)]
        )
        data = cm.empty()
        s_vless = cm.new_set(data, "VLESS", "vless")
        s_vless["proxies"] = [f"V{i}" for i in range(1, 7)]
        # Only V4, V5, V6 are verified direct -> must be prioritized even inside s_vless!
        cm.apply_direct_probe(data, {"V4": True, "V5": True, "V6": True}, nodes)
        s_13 = cm.new_set(data, "wg_main", "amneziawg")
        s_13["proxies"] = [f"E{i}" for i in range(1, 9)]
        s_14 = cm.new_set(data, "wg_main_end", "amneziawg")
        s_14["proxies"] = [f"X{i}" for i in range(1, 5)]

        c1, _ = cm.ensure_system_tun_chain(
            data, nodes, port=1888, enabled=True, slot=1,
            mode="triple_vless_awg", entry_sets=[s_vless["id"]], exit_sets=[s_14["id"]],
        )
        c2, _ = cm.ensure_system_tun_chain(
            data, nodes, port=1889, enabled=True, slot=2,
            mode="triple_vless_awg", entry_sets=[s_vless["id"]], exit_sets=[s_13["id"]],
        )
        r1, _ = cm.ensure_reserve_chain(
            data, nodes, enabled=True, slot=1,
            mode="triple_vless_awg", entry_sets=[s_vless["id"]], exit_sets=[s_14["id"]],
        )
        r2, _ = cm.ensure_reserve_chain(
            data, nodes, enabled=True, slot=2,
            mode="dual_awg_dual_awg", entry_sets=[s_13["id"]], exit_sets=[s_14["id"]],
        )

        # Direct VLESS prioritized inside user entry_sets
        self.assertEqual(set([c1["hops"][0]["ref"]] + cm.hop_parallel_nodes(c1["hops"][0])), {"V4", "V5", "V6"})

        # Exit pools strictly scoped to picked keys (no greedy reservation of whole set-14 / set-13)
        self.assertEqual(len(c1["hops"][1]["pool"]), 1)
        self.assertEqual(len(c2["hops"][1]["pool"]), 1)
        self.assertEqual(len(r1["hops"][1]["pool"]), 1)
        self.assertEqual(len(r2["hops"][1]["pool"]), 2)

        # All 4 keys of set-14 cleanly partitioned across c1 (1), r1 (1), r2 (2) with zero overlap!
        x_c1 = set(c1["hops"][1]["pool"])
        x_r1 = set(r1["hops"][1]["pool"])
        x_r2 = set(r2["hops"][1]["pool"])
        self.assertTrue(x_c1.isdisjoint(x_r1))
        self.assertTrue(x_c1.isdisjoint(x_r2))
        self.assertTrue(x_r1.isdisjoint(x_r2))
        self.assertEqual(x_c1 | x_r1 | x_r2, {"X1", "X2", "X3", "X4"})

        # Reserve 2 entries from set-13 must NOT pick Main 2's reserved exit from set-13!
        r2_entries = {r2["hops"][0]["ref"]} | set(cm.hop_parallel_nodes(r2["hops"][0]))
        self.assertTrue(r2_entries.isdisjoint(set(c2["hops"][1]["pool"])))

        # Idempotent with sync_sets / refresh: zero ping-pong!
        cm.sync_sets(data, nodes)
        self.assertFalse(cm.apply_system_tun_mode(
            data, c1, nodes, mode="triple_vless_awg", entry_sets=[s_vless["id"]], exit_sets=[s_14["id"]], slot=1,
        ))
        self.assertFalse(cm.apply_reserve_mode(
            data, r2, nodes, mode="dual_awg_dual_awg", entry_sets=[s_13["id"]], exit_sets=[s_14["id"]], slot=2,
        ))

    def test_rebind_restarts_parallel_reserves_and_unhealthy_primary_into_direct_xray(self):
        import gui
        from vless2socks.xray import config_builder as cb

        def mk_inst(sid, mode, healthy):
            i = mock.Mock()
            i.running = True
            i.is_transitioning = False
            i.cfg = {"sid": sid, "url": f"vless://u@h-{sid}.example:443?type=tcp"}
            i._bridge_port = None
            i._system_tun_mode = mode
            i._system_tun_restart_at = -1e9
            i.healthy = healthy
            return i

        primary_ok = mk_inst("P1", cb.SYSTEM_TUN_OFF, True)
        primary_dead = mk_inst("P1D", cb.SYSTEM_TUN_OFF, False)
        par_res = mk_inst("P2", cb.SYSTEM_TUN_OFF, True)
        app = mock.Mock()
        app.instances = [primary_ok, primary_dead, par_res]
        app.SYSTEM_TUN_URGENT_GAP_S = 5.0
        app.SYSTEM_TUN_RESTART_GAP_S = 60.0

        urgent = frozenset({"P1", "P1D", "P2"})
        keep_warm = frozenset({"P1", "P1D"})
        gui.VlessApp._system_tun_rebind(app, True, urgent, cb, urgent, keep_warm=keep_warm)
        self.assertFalse(primary_ok.restart_async.called)    # healthy primary stays warm across switch-on
        self.assertTrue(primary_dead.restart_async.called)   # unhealthy primary rebinds to xray-direct.exe
        self.assertTrue(par_res.restart_async.called)        # parallel reserve rebinds to xray-direct.exe immediately

    def test_two_pass_reserve_ownership_manual_main_does_not_starve_reserve_chains(self):
        # Exact live scenario: manual Main 1 (ref X1, pool X1..X4) & manual Main 2 (ref E2, pool E1..E4)
        # MUST NOT starve Reserve 1 (active ref X2, pool X1..X4) or Reserve 2 (hop0 E1+E3, active hop1 X3+X4)!
        nodes = (
            [_node(f"V{i}", "vless", f"v{i}.example", running=True, port=2500 + i) for i in range(1, 4)]
            + [_node(f"E{i}", "amneziawg", f"e{i}.example", running=True, port=2600 + i) for i in range(1, 5)]
            + [_node(f"X{i}", "amneziawg", f"x{i}.example", running=True, port=2700 + i) for i in range(1, 5)]
        )
        # Simulate stale host reservation where Main 1 currently holds X2/X3/X4 and Main 2 holds E1/E3
        for n in nodes:
            if n["sid"] in ("X1", "X2", "X3", "X4"):
                n["reserved"] = {"chain": "chain-22", "name": "Главный узел"}
            elif n["sid"] in ("E1", "E2", "E3", "E4"):
                n["reserved"] = {"chain": "chain-38", "name": "Главный узел 2"}
        data = {
            "sets": [],
            "chains": [
                {
                    "id": "chain-22", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
                    "hops": [
                        {"kind": "proxy", "ref": "V1", "type": "vless", "auto": True, "pool": ["V1"]},
                        {"kind": "proxy", "ref": "X1", "type": "amneziawg", "reserve": True, "auto": True,
                         "pool": ["X1", "X2", "X3", "X4"]},
                    ],
                },
                {
                    "id": "chain-38", "name": "Главный узел 2", "service": "system_tun_2", "auto": True, "port": 1889,
                    "hops": [
                        {"kind": "proxy", "ref": "V2", "type": "vless", "auto": True, "pool": ["V2"]},
                        {"kind": "proxy", "ref": "E2", "type": "amneziawg", "reserve": True, "auto": True,
                         "pool": ["E2", "E1", "E3", "E4"]},
                    ],
                },
                {
                    "id": "chain-30", "name": "Резервный узел", "reserve_node": True, "auto": True, "port": 1914,
                    "hops": [
                        {"kind": "proxy", "ref": "V3", "type": "vless", "auto": True, "pool": ["V3"]},
                        {"kind": "proxy", "ref": "X2", "type": "amneziawg", "reserve": True, "auto": True,
                         "pool": ["X2", "X1", "X3", "X4"]},
                    ],
                },
                {
                    "id": "chain-35", "name": "Резервный узел 2", "reserve_node": 2, "auto": True, "port": 1906,
                    "hops": [
                        {"kind": "proxy", "ref": "E1", "type": "amneziawg", "parallel": ["E3"], "auto": True,
                         "pool": ["E1", "E3", "E2", "E4"]},
                        {"kind": "proxy", "ref": "X3", "type": "amneziawg", "reserve": True, "parallel": ["X4"],
                         "auto": True, "pool": ["X3", "X4"]},
                    ],
                },
            ],
        }
        rs = cm.reserved_sids(data, nodes)
        # Pass 1 active exits: every chain gets its own active exit(s)!
        self.assertEqual(rs["X1"], "chain-22")
        self.assertEqual(rs["X2"], "chain-30")
        self.assertEqual(rs["X3"], "chain-35")
        self.assertEqual(rs["X4"], "chain-35")
        self.assertEqual(rs["E2"], "chain-38")
        # Pass 2 dormant pool: E4 is genuinely free (goes to chain-38), while E1 & E3 are active hop-1 entries of chain-35!
        self.assertEqual(rs["E4"], "chain-38")
        self.assertNotIn("E1", rs)
        self.assertNotIn("E3", rs)
        # No reserve_problem for rightful owners even while stale host reservation still says chain-22
        self.assertEqual(cm.reserve_problem("X2", nodes, None, data, "chain-30"), "")
        self.assertEqual(cm.reserve_problem("X3", nodes, None, data, "chain-35"), "")
        self.assertEqual(cm.reserve_problem("X4", nodes, None, data, "chain-35"), "")


if __name__ == "__main__":
    unittest.main()
