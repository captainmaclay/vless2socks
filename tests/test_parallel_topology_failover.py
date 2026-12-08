"""Comprehensive 3-tier parallel topology & failover chaos tests:
1. Default modes & aliases: Main 1/2 -> dual_awg (2×AWG) over @reserve ∥ @reserve2 (with 1-hop fallback if no reserves);
   Reserve 1/2 -> triple_vless_awg (3×VLESS → AWG, direct); aliases 2awg/2xawg/triple_awg/3awg/3xawg -> dual_awg.
2. Cycle-free DAG verification (Reserve never through Main; Main via @reserve ∥ @reserve2 passes cycle checks;
   Regular/On-Bridge chains via @main ∥ @main2; Reserve direct VLESS entries preserved in direct_sids).
3. Drop-each-parallel-leg chaos tests (ZERO outage / live fallback on EVERY drop):
   - Reserve 3×VLESS → AWG: drop VLESS #1 -> VLESS #2; drop VLESS #2 -> VLESS #3 (both par_active & real Xray balancer fallbackTag).
   - Main 2×AWG over @reserve ∥ @reserve2: drop @reserve -> @reserve2; drop @reserve2 -> stays UP on @reserve;
     drop AWG #1 -> Xray balancer switches to AWG #2; drop AWG #2 -> stays UP on AWG #1 with _is_reserve_only_sig_diff == True.
   - Regular / On-Bridge chain over @main ∥ @main2: drop @main -> @main2; drop @main2 -> stays UP on @main.
4. /api/state topology mode badges: topology_mode_label on chains & mode_label on EVERY hop for Reserve, Main, Regular chains.
5. gui._system_tun_spec assigns mtu=1280 for dual_awg.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MODS_CHAINS = ROOT / "mods" / "chains"
BACKEND_DIR = ROOT / "webui_proto" / "backend"
for _p in (str(ROOT), str(MODS_CHAINS), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import chains_model as cm  # noqa: E402
import chains_watcher as cw  # noqa: E402
import settings_manager as sm  # noqa: E402
from vless2socks import chain_runtime as crt  # noqa: E402


def _make_nodes(n_vless: int = 6, n_awg: int = 8) -> list[dict]:
    nodes: list[dict] = []
    for i in range(1, n_vless + 1):
        nodes.append({
            "sid": f"V{i}",
            "name": f"VLESS-{i}",
            "proto": "vless",
            "port": 10810 + i,
            "host": f"198.51.100.{i}",
            "running": True,
            "healthy": True,
            "bridge": True,
        })
    for i in range(1, n_awg + 1):
        nodes.append({
            "sid": f"A{i}",
            "name": f"AWG-{i}",
            "proto": "amneziawg",
            "port": 10830 + i,
            "host": f"203.0.113.{i}",
            "running": True,
            "healthy": True,
        })
    nodes.append({
        "sid": "W1",
        "name": "WG-Exit",
        "proto": "wireguard",
        "port": 10890,
        "host": "192.0.2.10",
        "running": True,
        "healthy": True,
    })
    return nodes


class _FakeHost:
    def __init__(self, nodes: list[dict]) -> None:
        self._nodes = nodes

    def node_list(self):
        return list(self._nodes)

    def node_conf(self, sid: str):
        n = next((x for x in self._nodes if x["sid"] == sid), None)
        if not n:
            return {"ok": False}
        proto = n["proto"]
        if proto == "vless":
            return {"ok": True, "url": f"vless://11111111-1111-1111-1111-111111111111@{n['host']}:443?security=none#{sid}"}
        if proto == "amneziawg":
            return {
                "ok": True,
                "url": (
                    f"amneziawg://AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=@{n['host']}:51820"
                    f"?publickey=BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=&address=10.0.0.2/32#{sid}"
                ),
            }
        return {"ok": True, "url": f"socks5://127.0.0.1:{n['port']}#{sid}"}


def _make_watcher(data: dict, nodes: list[dict]) -> cw.Watcher:
    w = cw.Watcher(
        host=_FakeHost(nodes),
        load=lambda: data,
        load_apps=lambda: {},
        save=lambda _d: None,
        save_state=lambda _s: None,
        load_state=lambda: {},
        notify=lambda _s: None,
        parallel=False,
    )
    w._step_data = data
    return w


class TestParallelTopologyDefaultsAndDAG(unittest.TestCase):
    def test_defaults_and_aliases(self):
        self.assertEqual(sm.DEFAULT_SYSTEM_TUN_MODE, "dual_awg")
        self.assertEqual(
            sm.SYSTEM_TUN_MODES,
            ("manual", "dual_awg", "triple_vless_plus_awg", "triple_vless_awg", "triple_awg_awg", "dual_awg_dual_awg"),
        )
        self.assertEqual(cm.DEFAULT_MAIN_MODE, "dual_awg")
        self.assertEqual(cm.DEFAULT_RESERVE_MODE, "triple_vless_plus_awg")
        self.assertEqual(cm.MAIN_MODE_DUAL_AWG, "dual_awg")
        self.assertEqual(cm.MAIN_MODE_TRIPLE_AWG, "dual_awg")
        self.assertEqual(cm.MAIN_MODE_TRIPLE_VLESS_PLUS_AWG, "triple_vless_plus_awg")
        self.assertEqual(cm.MAIN2_PARALLEL_ID, "@main2")
        self.assertEqual(cm.MAIN_CARRIER_IDS, ("@main", "@main2"))
        self.assertEqual(cm.CARRIER_IDS, ("@main", "@main2", "@reserve", "@reserve2"))

        for alias in (
            "2awg", "2xawg", "triple_awg", "3awg", "3xawg",
            "via_reserve", "via_reserves", "reserve_dual_awg",
            "DUAL_AWG", " 3XAWG ", " VIA_RESERVE ",
        ):
            self.assertEqual(sm._system_tun_mode_or(alias), "dual_awg", f"settings_manager alias {alias!r}")
            self.assertEqual(cm._norm_managed_mode(alias), "dual_awg", f"chains_model alias {alias!r}")

        for alias in ("3vless+awg", "3vless+1awg", "3vless_plus_awg", "triple_vless_plus_awg", " 3VLESS+AWG "):
            self.assertEqual(sm._system_tun_mode_or(alias), "triple_vless_plus_awg", f"settings_manager alias {alias!r}")
            self.assertEqual(cm._norm_managed_mode(alias), "triple_vless_plus_awg", f"chains_model alias {alias!r}")

        norm = sm.normalize_system_tun({})
        self.assertEqual(norm["mode"], "dual_awg")
        self.assertEqual(norm["mode2"], "dual_awg")

    def test_three_tier_default_topology_and_cycle_free_dag(self):
        nodes = _make_nodes()
        data = cm.empty()

        with mock.patch.object(cm, "reserve_settings", side_effect=lambda s: {"enabled": True, "stored": True, "default_all": False}), \
             mock.patch.object(cm, "parallel_nodes_enabled", return_value=True), \
             mock.patch.object(cm, "main2_enabled", return_value=True):
            # Tier 1: Reserve 1 & Reserve 2 default to triple_vless_plus_awg (1-hop: 3×VLESS + 1×AWG = 4 parallel nodes)
            r1, _ = cm.ensure_reserve_chain(data, nodes, enabled=True, slot=1, mode=cm.DEFAULT_RESERVE_MODE)
            r2, _ = cm.ensure_reserve_chain(data, nodes, enabled=True, slot=2, mode=cm.DEFAULT_RESERVE_MODE)
            self.assertIsNotNone(r1)
            self.assertIsNotNone(r2)
            r1["port"] = 20001
            r2["port"] = 20002

            by_sid = {n["sid"]: n for n in nodes}
            for rc in (r1, r2):
                self.assertTrue(rc.get("tun_bypass"))
                self.assertFalse(cm.reserve_rides_main(rc))
                self.assertEqual(len(rc["hops"]), 1)
                self.assertEqual(rc["node_hop"], 0)
                self.assertFalse(rc["exit_node"])
                par0 = cm.hop_parallel_nodes(rc["hops"][0])
                self.assertEqual(len(par0), 3)  # 1 ref + 3 parallel = 4 nodes on hop 0
                all_h0 = [rc["hops"][0]["ref"]] + par0
                vless_h0 = [s for s in all_h0 if by_sid[s]["proto"] == "vless"]
                awg_h0 = [s for s in all_h0 if by_sid[s]["proto"] == "amneziawg"]
                self.assertEqual(len(vless_h0), 3)
                self.assertEqual(len(awg_h0), 1)
                self.assertFalse(rc["hops"][0].get("reserve"))

            self.assertEqual(cm.default_reserve_carriers(data, slot=1), ["@reserve", "@reserve2"])
            self.assertEqual(cm.default_reserve_carriers(data, slot=2), ["@reserve2", "@reserve"])

            # Tier 2: Main 1 & Main 2 default to dual_awg (2×AWG) over @reserve ∥ @reserve2
            m1, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, slot=1, mode=cm.DEFAULT_MAIN_MODE)
            m2, _ = cm.ensure_system_tun_chain(data, nodes, port=1889, enabled=True, slot=2, mode=cm.DEFAULT_MAIN_MODE)
            self.assertIsNotNone(m1)
            self.assertIsNotNone(m2)

            self.assertEqual(len(m1["hops"]), 2)
            self.assertEqual(m1["hops"][0]["ref"], "@reserve")
            self.assertEqual(m1["hops"][0]["type"], "carrier")
            self.assertEqual(m1["hops"][0].get(cm.PARALLEL_KEY), ["@reserve2"])
            self.assertEqual(m1["hops"][1]["type"], "amneziawg")
            self.assertTrue(m1["hops"][1].get("reserve"))
            self.assertEqual(len(cm.hop_parallel_nodes(m1["hops"][1])), 1)  # 2 parallel AWG

            self.assertEqual(len(m2["hops"]), 2)
            self.assertEqual(m2["hops"][0]["ref"], "@reserve2")
            self.assertEqual(m2["hops"][0].get(cm.PARALLEL_KEY), ["@reserve"])
            self.assertEqual(m2["hops"][1]["type"], "amneziawg")
            self.assertTrue(m2["hops"][1].get("reserve"))
            self.assertEqual(len(cm.hop_parallel_nodes(m2["hops"][1])), 1)

            # Zero AWG key collisions across all 4 chains (Reserve 1 hop0 AWG, Reserve 2 hop0 AWG, Main 1 hop1, Main 2 hop1)
            r1_awg = {s for s in [r1["hops"][0]["ref"], *cm.hop_parallel_nodes(r1["hops"][0])] if by_sid[s]["proto"] == "amneziawg"}
            r2_awg = {s for s in [r2["hops"][0]["ref"], *cm.hop_parallel_nodes(r2["hops"][0])] if by_sid[s]["proto"] == "amneziawg"}
            m1_awg = {m1["hops"][1]["ref"], *cm.hop_parallel_nodes(m1["hops"][1])}
            m2_awg = {m2["hops"][1]["ref"], *cm.hop_parallel_nodes(m2["hops"][1])}
            self.assertEqual(len(r1_awg), 1)
            self.assertEqual(len(r2_awg), 1)
            self.assertEqual(len(r1_awg | r2_awg | m1_awg | m2_awg), 6)

            # Cycle-free DAG checks: Main using @reserve/@reserve2 passes WITHOUT false RESERVE_CYCLE
            self.assertEqual(cm.reserve_member_problem(m1, r1, 1, data), "")
            self.assertEqual(cm.reserve_member_problem(m1, r2, 2, data), "")
            self.assertEqual(cm.reserve_member_problem(m2, r1, 1, data), "")
            self.assertEqual(cm.reserve_member_problem(m2, r2, 2, data), "")
            self.assertEqual(cm.reserve_loop(data, m1, 1), "")
            self.assertEqual(cm.reserve_loop(data, m2, 2), "")
            self.assertEqual(cm.system_tun_problem(data, nodes, slot=1, setting={"enabled": True, "mode": "dual_awg"}), "")

            # Attempting to route Reserve 1 through Main is refused (prevents DAG cycle!)
            with self.assertRaises(ValueError) as ctx:
                cm.set_tun_bypass(data, r1["id"], False)
            self.assertIn("цикл" if "цикл" in str(ctx.exception) else "Главный", str(ctx.exception))

            # Tier 3: default_main_carriers returns [@main, @main2] when both exist & enabled
            self.assertEqual(
                cm.default_main_carriers(data, setting={"enabled": True, "main2_enabled": True}),
                ["@main", "@main2"],
            )
            self.assertEqual(
                cm.default_main_carriers(data, setting={"enabled": True, "main2_enabled": False}),
                ["@main"],
            )

            # Direct sids & tun_direct_plan include BOTH VLESS and AWG sids on Reserve 1 & 2 hop 0
            direct_sids = set(cm.system_tun_direct_sids(data, nodes, setting={"enabled": True, "mode": "dual_awg"}))
            plan_sids = set(cm.tun_direct_plan(data, nodes, setting={"enabled": True, "mode": "dual_awg"}))
            for rc in (r1, r2):
                all_h0 = [rc["hops"][0]["ref"], *cm.hop_parallel_nodes(rc["hops"][0])]
                for sid in all_h0:
                    self.assertIn(sid, direct_sids)
                    self.assertIn(sid, plan_sids)

            # Watcher parallel_members resolves mixed VLESS + AWG on Reserve hop 0 via local SOCKS sockets
            w = _make_watcher(data, nodes)
            par_r1 = w.parallel_members(r1, nodes, None, 0)
            self.assertEqual(len(par_r1[0]), 3)
            for psid, target in par_r1[0]:
                self.assertEqual(target, f"socket:{by_sid[psid]['port']}")
            self.assertTrue(any(by_sid[psid]["proto"] == "amneziawg" for psid, _ in par_r1[0]))

            # Normalize preserves type="carrier" and both hops on Main 1 & 2, and 1-hop 4-parallel on Reserve 1
            norm_data = cm.normalize(data)
            nm1 = cm.system_tun_chain(norm_data, slot=1)
            self.assertEqual(nm1["hops"][0]["ref"], "@reserve")
            self.assertEqual(nm1["hops"][0]["type"], "carrier")
            self.assertEqual(nm1["hops"][0].get(cm.PARALLEL_KEY), ["@reserve2"])
            nr1 = cm.reserve_chain(norm_data, 1)
            self.assertEqual(len(nr1["hops"]), 1)
            self.assertEqual(len(cm.hop_parallel_nodes(nr1["hops"][0])), 3)

    def test_main_dual_awg_fallback_1hop_when_no_reserves(self):
        nodes = _make_nodes()
        data = cm.empty()
        m1, changed = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, slot=1, mode="dual_awg")
        self.assertTrue(changed)
        self.assertIsNotNone(m1)
        self.assertEqual(len(m1["hops"]), 1)
        self.assertEqual(m1["hops"][0]["type"], "amneziawg")
        self.assertEqual(len(cm.hop_parallel_nodes(m1["hops"][0])), 1)  # 2×AWG directly
        info_1h = cm.system_tun_mode_info(data, nodes, setting={"enabled": True, "mode": "dual_awg"}, slot=1)
        self.assertEqual(len(info_1h["entries"]), 2)
        self.assertTrue(all(e["proto"] == "amneziawg" for e in info_1h["entries"]))
        self.assertEqual(info_1h["exits"], [])

    def test_ensure_main_reserves_auto_enables_creates_and_builds_mode_info(self):
        nodes = _make_nodes()
        data = cm.empty()
        cfg: dict = {
            cm.PARALLEL_NODES_KEY: False,
            cm.RESERVE2_KEY: {"enabled": False, "default_all": True, "mode": "triple_vless_plus_awg"},
        }

        def fake_get(key, default=None):
            return cfg.get(key, default)

        def fake_set(key, val):
            cfg[key] = val

        changed = cm.ensure_main_reserves(data, nodes, set_setting=fake_set, get=fake_get)
        self.assertTrue(changed)
        self.assertTrue(cfg[cm.PARALLEL_NODES_KEY])
        self.assertTrue(cfg[cm.RESERVE2_KEY]["enabled"])
        self.assertTrue(cfg[cm.RESERVE2_KEY]["default_all"])  # preserved
        self.assertEqual(cfg[cm.RESERVE2_KEY]["mode"], "triple_vless_plus_awg")

        r1 = cm.reserve_chain(data, 1)
        r2 = cm.reserve_chain(data, 2)
        self.assertIsNotNone(r1)
        self.assertIsNotNone(r2)
        self.assertTrue(r1["tun_bypass"])
        self.assertTrue(r2["tun_bypass"])
        self.assertFalse(cm.reserve_rides_main(r1))
        self.assertFalse(cm.reserve_rides_main(r2))

        # Existing reserve chain without tun_bypass (and parallel_main not True) gets tun_bypass=True restored
        r1["tun_bypass"] = False
        self.assertTrue(cm.ensure_main_reserves(data, nodes, set_setting=fake_set, get=fake_get))
        self.assertTrue(r1["tun_bypass"])

        with mock.patch.object(cm, "reserve_settings", side_effect=lambda s, get=None: cm.reserve_settings.__wrapped__(s) if hasattr(cm.reserve_settings, "__wrapped__") else {"enabled": True, "stored": True, "default_all": False}), \
             mock.patch.object(cm, "parallel_nodes_enabled", return_value=True):
            self.assertEqual(cm.default_reserve_carriers(data, slot=1, get=fake_get), ["@reserve", "@reserve2"])
            self.assertEqual(cm.default_reserve_carriers(data, slot=2, get=fake_get), ["@reserve2", "@reserve"])

            m1, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, slot=1, mode="dual_awg")
            m2, _ = cm.ensure_system_tun_chain(data, nodes, port=1889, enabled=True, slot=2, mode="dual_awg")
            cm.apply_reserve_mode(data, r1, nodes, slot=1)
            cm.apply_reserve_mode(data, r2, nodes, slot=2)

            self.assertEqual(len(m1["hops"]), 2)
            self.assertEqual(m1["hops"][0]["ref"], "@reserve")
            self.assertEqual(m1["hops"][0].get(cm.PARALLEL_KEY), ["@reserve2"])
            self.assertTrue(m1["hops"][1].get("reserve"))
            self.assertEqual(len(m2["hops"]), 2)
            self.assertEqual(m2["hops"][0]["ref"], "@reserve2")
            self.assertEqual(m2["hops"][0].get(cm.PARALLEL_KEY), ["@reserve"])

            info1 = cm.system_tun_mode_info(data, nodes, setting={"enabled": True, "mode": "dual_awg"}, slot=1)
            self.assertEqual([e["sid"] for e in info1["entries"]], ["@reserve", "@reserve2"])
            self.assertEqual([e["name"] for e in info1["entries"]], ["Резервный узел", "Резервный узел 2"])
            self.assertTrue(all(e["proto"] == "chain" and e["running"] is True for e in info1["entries"]))
            self.assertEqual(len(info1["exits"]), 2)
            self.assertTrue(all(x["proto"] == "amneziawg" for x in info1["exits"]))

            info2 = cm.system_tun_mode_info(data, nodes, setting={"enabled": True, "main2_enabled": True, "mode2": "dual_awg"}, slot=2)
            self.assertEqual([e["sid"] for e in info2["entries"]], ["@reserve2", "@reserve"])
            self.assertEqual(len(info2["exits"]), 2)


class TestChaosParallelFailover(unittest.TestCase):
    def test_chaos_reserve_triple_vless_plus_awg_drop_each_of_4_legs(self):
        """Reserve 3×VLESS + AWG (1-hop mixed parallel):
        drop VLESS #1 -> VLESS #2 -> VLESS #3 -> AWG #1 (and drop AWG #1 -> stays UP on VLESS #1),
        verified BOTH via chains_model.par_active AND real chain_runtime.build_chain_config Xray balancer fallbackTag."""
        nodes = _make_nodes()
        by_sid = {n["sid"]: n for n in nodes}
        data = cm.empty()
        r1, _ = cm.ensure_reserve_chain(data, nodes, enabled=True, slot=1, mode="triple_vless_plus_awg")
        r1["port"] = 20001
        self.assertEqual(len(r1["hops"]), 1)
        v1 = r1["hops"][0]["ref"]
        par = cm.hop_parallel_nodes(r1["hops"][0])
        self.assertEqual(len(par), 3)
        v2, v3, awg1 = par
        self.assertEqual(by_sid[v1]["proto"], "vless")
        self.assertEqual(by_sid[v2]["proto"], "vless")
        self.assertEqual(by_sid[v3]["proto"], "vless")
        self.assertEqual(by_sid[awg1]["proto"], "amneziawg")

        # 1. Verify par_active priority ladder across ALL 4 parallel legs on hop 0
        # All 4 alive -> VLESS #1 active (index 0)
        self.assertEqual(
            cm.par_active([
                {"sid": v1, "ok": True},
                {"sid": v2, "ok": True},
                {"sid": v3, "ok": True},
                {"sid": awg1, "ok": True},
            ]),
            0,
        )
        # Drop VLESS #1 -> fails over to VLESS #2 (index 1)
        self.assertEqual(
            cm.par_active([
                {"sid": v1, "ok": False},
                {"sid": v2, "ok": True},
                {"sid": v3, "ok": True},
                {"sid": awg1, "ok": True},
            ]),
            1,
        )
        # Drop VLESS #1 & #2 -> fails over to VLESS #3 (index 2)
        self.assertEqual(
            cm.par_active([
                {"sid": v1, "ok": False},
                {"sid": v2, "ok": False},
                {"sid": v3, "ok": True},
                {"sid": awg1, "ok": True},
            ]),
            2,
        )
        # Drop VLESS #1, #2 & #3 -> fails over to AWG #1 (index 3)
        self.assertEqual(
            cm.par_active([
                {"sid": v1, "ok": False},
                {"sid": v2, "ok": False},
                {"sid": v3, "ok": False},
                {"sid": awg1, "ok": True},
            ]),
            3,
        )
        # Drop AWG #1 -> stays UP on VLESS #1 (index 0)
        self.assertEqual(
            cm.par_active([
                {"sid": v1, "ok": True},
                {"sid": v2, "ok": True},
                {"sid": v3, "ok": True},
                {"sid": awg1, "ok": False},
            ]),
            0,
        )

        # 2. Verify REAL Xray config generated by chain_runtime.build_chain_config chains ALL 4 legs via fallbackTag
        cfg = crt.build_chain_config(
            r1,
            hop1_port=by_sid[v1]["port"],
            urls=[],
            probe_ports=[30001],
            socket_ports={},
            parallel={
                0: {
                    "probe": 30010,
                    "members": [
                        (f"socket:{by_sid[v2]['port']}", 30011),
                        (f"socket:{by_sid[v3]['port']}", 30012),
                        (f"socket:{by_sid[awg1]['port']}", 30013),
                    ],
                }
            },
        )
        balancers = {b["tag"]: b for b in cfg["routing"]["balancers"]}
        self.assertIn("lvl-1", balancers)
        self.assertIn("lvl-1-1", balancers)
        self.assertIn("lvl-1-2", balancers)
        self.assertIn("lvl-1-3", balancers)
        # Priority ladder: hop1p0 (V1) -> lvl-1-1 (V2) -> lvl-1-2 (V3) -> lvl-1-3 (AWG1)
        self.assertEqual(balancers["lvl-1"]["selector"], ["hop1p0"])
        self.assertEqual(balancers["lvl-1"]["fallbackTag"], "lvl-1-1")
        self.assertEqual(balancers["lvl-1-1"]["selector"], ["hop1p1"])
        self.assertEqual(balancers["lvl-1-1"]["fallbackTag"], "lvl-1-2")
        self.assertEqual(balancers["lvl-1-2"]["selector"], ["hop1p2"])
        self.assertEqual(balancers["lvl-1-2"]["fallbackTag"], "lvl-1-3")
        self.assertEqual(balancers["lvl-1-3"]["selector"], ["hop1p3"])
        self.assertIn("observatory", cfg)
        obs_sub = set(cfg["observatory"]["subjectSelector"])
        self.assertIn("hop1p", obs_sub)
        out_tags = {o["tag"] for o in cfg["outbounds"]}
        self.assertTrue({"hop1p0", "hop1p1", "hop1p2", "hop1p3"}.issubset(out_tags))

    def test_chaos_main_dual_awg_over_reserves_drop_each_carrier_and_awg_leg(self):
        """Main 2×AWG over @reserve ∥ @reserve2:
        - drop @reserve -> _resolve_carrier_via switches to @reserve2
        - drop @reserve2 -> stays UP on @reserve
        - drop AWG #1 -> Xray balancer switches to AWG #2
        - drop AWG #2 -> stays UP on AWG #1 AND _is_reserve_only_sig_diff == True (no destructive restart)."""
        nodes = _make_nodes()
        data = cm.empty()

        with mock.patch.object(cm, "reserve_settings", side_effect=lambda s: {"enabled": True, "stored": True, "default_all": False}), \
             mock.patch.object(cm, "parallel_nodes_enabled", return_value=True), \
             mock.patch.object(cm, "main2_enabled", return_value=True):
            r1, _ = cm.ensure_reserve_chain(data, nodes, enabled=True, slot=1, mode="triple_vless_plus_awg")
            r2, _ = cm.ensure_reserve_chain(data, nodes, enabled=True, slot=2, mode="triple_vless_plus_awg")
            r1["port"], r2["port"] = 20001, 20002
            m1, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, slot=1, mode="dual_awg")

            w = _make_watcher(data, nodes)
            w.reserve_rcs = {1: r1, 2: r2}
            w.reserve_rc = r1
            w._reserved = {
                m1["hops"][1]["ref"]: m1["id"],
                cm.hop_parallel_nodes(m1["hops"][1])[0]: m1["id"],
            }

            # Healthy state: primary @reserve (20001) + parallel @reserve2 (20002)
            w.chain_state[r1["id"]] = {"running": True, "ok": True}
            w.chain_state[r2["id"]] = {"running": True, "ok": True}
            via, err = w._resolve_carrier_via(data, m1)
            self.assertEqual((via, err), (20001, ""))
            par = w.parallel_members(m1, nodes, None, 0)
            self.assertIn(("@reserve2", "socket:20002"), par[0])
            self.assertEqual(len(par[1]), 1)  # 2nd AWG parallel leg

            # Chaos 1: drop @reserve (Reserve 1 goes down) -> seamlessly switches to @reserve2 (20002)
            w.chain_state[r1["id"]] = {"running": False, "ok": False}
            via_drop_r1, err_drop_r1 = w._resolve_carrier_via(data, m1)
            self.assertEqual((via_drop_r1, err_drop_r1), (20002, ""))
            self.assertEqual(w._carrier_override.get(m1["id"]), "@reserve2")
            # While overridden to @reserve2, @reserve remains in parallel_members for health monitoring & return
            par_over = w.parallel_members(m1, nodes, None, 0)
            self.assertIn(("@reserve", "socket:20001"), par_over[0])

            # Chaos 2: Reserve 1 recovers, drop @reserve2 -> stays UP on @reserve (20001)
            w._carrier_override.pop(m1["id"], None)
            w.chain_state[r1["id"]] = {"running": True, "ok": True}
            w.chain_state[r2["id"]] = {"running": False, "ok": False}
            via_drop_r2, err_drop_r2 = w._resolve_carrier_via(data, m1)
            self.assertEqual((via_drop_r2, err_drop_r2), (20001, ""))

            # Chaos 3: drop AWG #1 -> Xray balancer on hop 1 switches to AWG #2 (hop1p0 -> lvl-1-1 -> hop1p1)
            cfg = crt.build_chain_config(
                m1,
                hop1_port=20001,
                urls=[],
                probe_ports=[30101, 30102],
                socket_ports={1: 31001},
                parallel={
                    0: {"probe": 30110, "members": [("socket:20002", 30111)]},
                    1: {"probe": 30120, "members": [("socket:31002", 30121)]},
                },
            )
            balancers = {b["tag"]: b for b in cfg["routing"]["balancers"]}
            self.assertEqual(balancers["lvl-1"]["selector"], ["hop1p0"])
            self.assertEqual(balancers["lvl-1"]["fallbackTag"], "lvl-1-1")
            self.assertEqual(balancers["lvl-1-1"]["selector"], ["hop1p1"])
            self.assertEqual(balancers["lvl-2"]["selector"], ["hop2p0"])
            self.assertEqual(balancers["lvl-2"]["fallbackTag"], "lvl-2-1")
            self.assertEqual(balancers["lvl-2-1"]["selector"], ["hop2p1"])

            awg1 = m1["hops"][1]["ref"]
            awg2 = cm.hop_parallel_nodes(m1["hops"][1])[0]
            self.assertEqual(cm.par_active([{"sid": awg1, "ok": False}, {"sid": awg2, "ok": True}]), 1)
            self.assertEqual(cm.par_active([{"sid": awg1, "ok": True}, {"sid": awg2, "ok": False}]), 0)

            # Chaos 4: drop AWG #2 -> stays UP on AWG #1 with _is_reserve_only_sig_diff == True (no destructive restart)
            old_parts = w._plain_parts(
                cw.sig_chain(m1), 20001, ["socket:31001"], None, 0, 0, [],
                {"private": ["1:u1", f"1:p:{awg2}:u2"], "parallel_urls": [f"1:{awg2}:u2"]},
            )
            new_parts = w._plain_parts(
                cw.sig_chain(m1), 20001, ["socket:31001"], None, 0, 0, [],
                {"private": ["1:u1"], "parallel_urls": []},
            )
            self.assertTrue(cw.Watcher._is_reserve_only_sig_diff(old_parts, new_parts))

    def test_chaos_tier3_regular_and_onbridge_over_dual_main_drop_each_main(self):
        """Tier 3 (Regular & On-Bridge chains) over @main ∥ @main2:
        - BOTH @main and @main2 are present as parallel carrier legs
        - Drop @main -> switches to @main2 (1889)
        - Drop @main2 -> stays UP on @main (1888)."""
        nodes = _make_nodes()
        data = cm.empty()

        with mock.patch.object(cm, "reserve_settings", side_effect=lambda s: {"enabled": True, "stored": True, "default_all": False}), \
             mock.patch.object(cm, "parallel_nodes_enabled", return_value=True), \
             mock.patch.object(cm, "system_tun_on", return_value=True), \
             mock.patch.object(cm, "main2_enabled", return_value=True), \
             mock.patch.object(cm, "chains_main_port", return_value=1888), \
             mock.patch.object(cm, "system_tun_port", side_effect=lambda slot=1: 1889 if slot == 2 else 1888):
            m1, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, slot=1, mode="dual_awg")
            m2, _ = cm.ensure_system_tun_chain(data, nodes, port=1889, enabled=True, slot=2, mode="dual_awg")
            m1["port"], m2["port"] = 1888, 1889

            # 1) Bridgeless On-Bridge chain riding @main
            ob_carrier = {
                "id": "chain-10",
                "name": "On-Bridge · WG-Exit",
                "service": cm.SERVICE_ONBRIDGE,
                "node": "W1",
                "hops": [{"kind": "proxy", "ref": "@main", "auto": False}, {"kind": "proxy", "ref": "W1"}],
                "node_hop": 1,
                "exit_node": True,
            }
            # 2) Regular chain with parallel_main=True
            reg_par = {
                "id": "chain-11",
                "name": "Regular Parallel",
                "parallel_main": True,
                "hops": [{"kind": "proxy", "ref": "V1"}, {"kind": "proxy", "ref": "V2"}],
                "node_hop": 0,
                "exit_node": False,
            }
            # 3) Regular chain with through_main (default: no tun_bypass, no parallel_main)
            reg_tm = {
                "id": "chain-12",
                "name": "Regular ThroughMain",
                "hops": [{"kind": "proxy", "ref": "V3"}, {"kind": "proxy", "ref": "V4"}],
                "node_hop": 0,
                "exit_node": False,
            }
            data["chains"].extend([ob_carrier, reg_par, reg_tm])

            w = _make_watcher(data, nodes)
            w.chain_state[m1["id"]] = {"running": True, "ok": True}
            w.chain_state[m2["id"]] = {"running": True, "ok": True}

            # All 3 Tier-3 chains have BOTH @main and @main2 parallel carrier legs!
            self.assertEqual(w._carrier_candidates(ob_carrier), ["@main", "@main2"])
            par_ob = w.parallel_members(ob_carrier, nodes, None, 1)
            self.assertIn(("@main2", "socket:1889"), par_ob[0])

            par_p = w.parallel_members(reg_par, nodes, None, 0)
            self.assertEqual(par_p[0][:2], [("@main", "socket:1888"), ("@main2", "socket:1889")])

            par_tm = w.parallel_members(reg_tm, nodes, None, 0)
            self.assertEqual(par_tm[0][:2], [("@main", "socket:1888"), ("@main2", "socket:1889")])

            # Drop @main -> On-Bridge carrier immediately switches via to @main2 (1889)
            w.chain_state[m1["id"]] = {"running": False, "ok": False}
            via_m1_down, err_m1_down = w._resolve_carrier_via(data, ob_carrier)
            self.assertEqual((via_m1_down, err_m1_down), (1889, ""))
            self.assertEqual(w._carrier_override.get(ob_carrier["id"]), "@main2")

            # Also verify _failover_carrier switches @main -> @main2 when probe of 1888 fails and 1889 succeeds
            w._carrier_override.pop(ob_carrier["id"], None)
            w.chain_state[m1["id"]] = {"running": True, "ok": True}
            with mock.patch.object(w, "_probe_many", return_value={1889: (True, 25)}):
                chosen = w._failover_carrier(ob_carrier["id"], ob_carrier, via=1888)
            self.assertEqual(chosen, "@main2")

            # Drop @main2 -> stays UP on @main (1888)
            w._carrier_override.pop(ob_carrier["id"], None)
            w.chain_state[m1["id"]] = {"running": True, "ok": True}
            w.chain_state[m2["id"]] = {"running": False, "ok": False}
            via_m2_down, err_m2_down = w._resolve_carrier_via(data, ob_carrier)
            self.assertEqual((via_m2_down, err_m2_down), (1888, ""))


class TestApiTopologyModesAndGuiMtu(unittest.TestCase):
    def test_api_state_topology_and_per_hop_mode_labels(self):
        """GET /api/state exposes topology_mode_label on every chain AND mode_label on EVERY hop
        for Reserve, Main, and Regular chains."""
        with tempfile.TemporaryDirectory() as td:
            prev_dir = os.environ.get("PROTO_DATA_DIR")
            prev_sm = sys.modules.get("settings_manager")
            os.environ["PROTO_DATA_DIR"] = td
            try:
                importlib.reload(cm)
                import server as srv
                srv = importlib.reload(srv)
                srv.configure("sandbox")

                nodes = _make_nodes(n_vless=6, n_awg=8)
                srv.NODES_FILE.write_text(json.dumps(nodes, ensure_ascii=False), encoding="utf-8")
                srv.B.set_(srv.PARALLEL_DEFAULT_KEY, False)
                srv.B.set_(srv.PARALLEL_NODES_KEY, True)
                srv.B.set_(srv.RESERVE_POOL_KEY, {"nodes": [], "auto": False, "default_all": False})
                srv.B.set_(srv.RESERVE2_KEY, {"enabled": True, "default_all": False})
                srv.B.set_(srv.SYSTUN_KEY, dict(srv.SYSTUN_DEFAULTS))
                srv.cm.save(srv.cm.empty(), srv.B.set_)

                # Drive real FastAPI route handlers (works in both .venv and webui_proto/.venv)
                srv.put_parallel_nodes({"enabled": True})
                srv.put_reserve2_setting({"enabled": True})
                srv.put_system_tun({"enabled": True, "main2_enabled": True})
                reg_res = srv.create_chain({
                    "name": "Regular Test",
                    "hops": [{"kind": "proxy", "ref": "V5"}, {"kind": "proxy", "ref": "V6"}],
                })
                reg_id = reg_res["id"]

                st = srv.get_state()
                chains = {ch["id"]: ch for ch in st["chains"]}

                r1_ch = next(ch for ch in chains.values() if ch.get("reserve_slot") == 1)
                r2_ch = next(ch for ch in chains.values() if ch.get("reserve_slot") == 2)
                m1_ch = next(ch for ch in chains.values() if ch.get("main_slot") == 1)
                m2_ch = next(ch for ch in chains.values() if ch.get("main_slot") == 2)
                reg_ch = chains[reg_id]

                # Reserve chains: topology_mode_label == "3×VLESS + AWG", 1 hop with "3×VLESS + 1×AWG (∥)"
                for rch in (r1_ch, r2_ch):
                    self.assertEqual(rch["topology_mode"], "triple_vless_plus_awg")
                    self.assertEqual(rch["topology_mode_label"], "3×VLESS + AWG")
                    self.assertEqual(len(rch["hops"]), 1)
                    self.assertEqual(rch["hops"][0]["mode_label"], "3×VLESS + 1×AWG (∥)")
                    self.assertEqual(len(rch["hops"][0].get("parallel") or []), 3)

                # Main 1 & 2: topology_mode_label == "Через резервы (@reserve ∥ @reserve2) → 2×AWG" (or reversed for Main 2)
                self.assertEqual(m1_ch["topology_mode"], "dual_awg")
                self.assertEqual(m1_ch["topology_mode_label"], "Через резервы (@reserve ∥ @reserve2) → 2×AWG")
                self.assertEqual(len(m1_ch["hops"]), 2)
                self.assertEqual(m1_ch["hops"][0]["mode"], "carrier")
                self.assertEqual(m1_ch["hops"][0]["mode_label"], "@reserve ∥ @reserve2 · 3×VLESS + AWG")
                self.assertEqual(m1_ch["hops"][1]["mode_label"], "2×AWG (∥)")

                self.assertEqual(m2_ch["topology_mode"], "dual_awg")
                self.assertEqual(m2_ch["topology_mode_label"], "Через резервы (@reserve2 ∥ @reserve) → 2×AWG")
                self.assertEqual(m2_ch["hops"][1]["mode_label"], "2×AWG (∥)")

                # Regular chain: through @main ∥ @main2, every hop has mode_label
                self.assertEqual(reg_ch["topology_mode"], "through_main")
                self.assertEqual(reg_ch["topology_mode_label"], "Через @main ∥ @main2")
                self.assertEqual(reg_ch["via_main_carriers"], ["@main", "@main2"])
                self.assertIn("@main ∥ @main2", reg_ch["via_main_mode_label"])
                for hop in reg_ch["hops"]:
                    self.assertTrue(hop.get("mode_label"), f"missing mode_label on hop {hop}")
            finally:
                if prev_sm is not None:
                    sys.modules["settings_manager"] = prev_sm
                if prev_dir is None:
                    os.environ.pop("PROTO_DATA_DIR", None)
                else:
                    os.environ["PROTO_DATA_DIR"] = prev_dir

    def test_gui_system_tun_spec_assigns_mtu_1280_for_dual_awg(self):
        import gui
        from vless2socks import system_tun as S

        class DummyApp:
            SYSTEM_TUN_MAX_FALLBACK_PORTS = 2
            instances = []
            _system_tun_ips = {}

            def _system_tun_module(self):
                return S

            def _system_tun_load_chains_state(self):
                return {}

            def _system_tun_nodes(self):
                return []

        app = DummyApp()
        for mode_val in ("dual_awg", "dual_awg_dual_awg", "triple_awg"):
            setting = {"enabled": True, "port": 1888, "tun_name": "v2s-system", "mode": mode_val}
            with mock.patch.object(gui.VlessApp, "_system_tun_extra_domains", return_value=[]), \
                 mock.patch.object(gui.VlessApp, "_system_tun_app_rules", return_value=[]), \
                 mock.patch.object(gui.VlessApp, "_system_tun_fallback_ports", return_value=[]):
                spec = gui.VlessApp._system_tun_spec(app, setting, {}, frozenset())
            self.assertEqual(spec.mtu, 1280, f"mode={mode_val} should get mtu=1280")


if __name__ == "__main__":
    unittest.main()
