"""Unit tests for managed chain modes (Main 1/2, Reserve 1/2) backend model/picker fixes:
- protocol-incompatible saved entry_sets/exit_sets fallback (vs compatible-empty / missing sets);
- _build_mode_info / system_tun_mode_info / reserve_mode_info consistent pre-click evaluation,
  filtering of other-chain reservations / reserve_problem / watcher_hold, and Russian fallback notes;
- _apply_managed_chain_mode filtering (watcher_hold, reserve_problem, never stealing other_reserved),
  healthy > running ranking, and fallback_vless stability guard;
- _node_host server_key fallback and gui._system_tun_nodes() server_key exposure.

No Tk GUI, no live processes, no IPC, no network calls.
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
from vless2socks.url import AmneziaWGServer  # noqa: E402


def _node(
    sid: str,
    proto: str,
    host: str = "",
    *,
    running: bool = False,
    healthy=None,
    port: int = 1080,
    name: str = "",
    server_key: str = "",
    **extra,
) -> dict:
    row = {"sid": sid, "name": name or sid, "proto": proto, "running": running, "port": port}
    if healthy is not None:
        row["healthy"] = healthy
    if host:
        row["host"] = host
    if server_key:
        row["server_key"] = server_key
    row.update(extra)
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


class ManagedModesModelFixesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sf = Path(self.tmp.name) / "settings.json"
        self._orig_sf = sm.SETTINGS_FILE
        sm.SETTINGS_FILE = self.sf
        sm._cache = None
        self.addCleanup(self._restore_sf)
        # Ensure local watcher hold state does not leak into unit tests
        p_hold = mock.patch.object(cm, "watcher_hold", return_value="")
        p_hold.start()
        self.addCleanup(p_hold.stop)

    def _restore_sf(self):
        sm.SETTINGS_FILE = self._orig_sf
        sm._cache = None

    # ── 1. Protocol-incompatible saved sets fallback ──

    def test_incompatible_saved_sets_fallback_vs_empty_compatible_and_missing(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=True, port=1081),
            _node("V2", "vless", "v2.example", running=True, port=1082),
            _node("A1", "amneziawg", "a1.example", running=True, port=1091),
            _node("A2", "amneziawg", "a2.example", running=True, port=1092),
            _node("A3", "amneziawg", "a3.example", running=True, port=1093),
            _node("A4", "amneziawg", "a4.example", running=True, port=1094),
        ]
        data = cm.empty()
        cm.apply_direct_probe(data, {"V2": True}, nodes)
        s_vless = cm.new_set(data, "VLESS-Only", "vless")
        s_vless["proxies"] = ["V1", "V2"]
        s_awg_empty = cm.new_set(data, "AWG-Empty", "amneziawg")
        s_awg_empty["proxies"] = []
        s_awg = cm.new_set(data, "AWG-Only", "amneziawg")
        s_awg["proxies"] = ["A1", "A2"]

        # VLESS-only user set requested for amneziawg -> falls back to all AWG nodes
        cands, valid = cm._mode_candidates(data, nodes, "amneziawg", [s_vless["id"]])
        self.assertEqual(valid, [])
        self.assertEqual(cands, ["A1", "A2", "A3", "A4"])

        # Built-in all:vless requested for amneziawg -> falls back to all AWG nodes
        cands_bi, valid_bi = cm._mode_candidates(data, nodes, "amneziawg", ["all:vless"])
        self.assertEqual(valid_bi, [])
        self.assertEqual(cands_bi, ["A1", "A2", "A3", "A4"])

        # AWG-only set requested for vless with prefer_direct=True -> falls back to direct_set first + rest
        cands_v, valid_v = cm._mode_candidates(data, nodes, "vless", [s_awg["id"]], prefer_direct=True)
        self.assertEqual(valid_v, [])
        self.assertEqual(cands_v, ["V2", "V1"])

        # Explicit compatible-proto empty set -> NO fallback!
        cands_empty, valid_empty = cm._mode_candidates(data, nodes, "amneziawg", [s_awg_empty["id"]])
        self.assertEqual(cands_empty, [])
        self.assertEqual(valid_empty, [s_awg_empty["id"]])

        # Deleted / non-existent set -> NO fallback!
        cands_missing, valid_missing = cm._mode_candidates(data, nodes, "amneziawg", ["set-999"])
        self.assertEqual(cands_missing, [])
        self.assertEqual(valid_missing, [])

    def test_switching_to_awg_mode_with_persisted_vless_entry_set_keeps_tun_up(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=True, port=1081),
            _node("A1", "amneziawg", "a1.example", running=True, port=1091),
            _node("A2", "amneziawg", "a2.example", running=True, port=1092),
            _node("A3", "amneziawg", "a3.example", running=True, port=1093),
            _node("A4", "amneziawg", "a4.example", running=True, port=1094),
        ]
        data = cm.empty()
        s_vless = cm.new_set(data, "VLESS-Saved", "vless")
        s_vless["proxies"] = ["V1"]

        for mode, exp_en, exp_ex in (("triple_awg_awg", 3, 1), ("dual_awg_dual_awg", 2, 2)):
            st = sm.set_system_tun(enabled=True, port=1888, mode=mode, entry_sets=[s_vless["id"]], exit_sets=[])
            ch, _ = cm.ensure_system_tun_chain(
                data, nodes, port=1888, enabled=True, mode=mode, entry_sets=[s_vless["id"]], exit_sets=[],
            )
            self.assertIsNotNone(ch)
            self.assertEqual(len(ch["hops"]), 2)
            self.assertEqual(ch["hops"][0]["type"], "amneziawg")
            self.assertEqual(len([ch["hops"][0]["ref"]] + cm.hop_parallel_nodes(ch["hops"][0])), exp_en)
            self.assertEqual(len([ch["hops"][1]["ref"]] + cm.hop_parallel_nodes(ch["hops"][1])), exp_ex)
            # System TUN must NOT be torn down by system_tun_problem
            self.assertEqual(cm.system_tun_problem(data, nodes, slot=1, setting=st), "")
            # Mode info reports ready=True with a concise Russian note and keeps all standard keys
            info = cm.system_tun_mode_info(data, nodes, st, slot=1)
            self.assertEqual(
                set(info.keys()),
                {"mode", "vless_count", "awg_count", "modes", "entries", "exits", "warning"},
            )
            self.assertTrue(info["modes"][mode]["ready"])
            self.assertFalse(info["modes"][mode]["degraded"])
            self.assertIn("AWG", info["modes"][mode]["note"])
            self.assertIn("AWG", info["warning"])

    # ── 2. _build_mode_info pre-click readiness & reservation/problem/hold filtering ──

    def test_mode_info_evaluates_sets_for_inactive_modes_before_clicking(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=True, port=1081),
            _node("V2", "vless", "v2.example", running=True, port=1082),
            _node("V3", "vless", "v3.example", running=True, port=1083),
            _node("A1", "amneziawg", "a1.example", running=True, port=1091),
            _node("A2", "amneziawg", "a2.example", running=True, port=1092),
            _node("A3", "amneziawg", "a3.example", running=True, port=1093),
            _node("A4", "amneziawg", "a4.example", running=True, port=1094),
        ]
        data = cm.empty()
        s_vless = cm.new_set(data, "VLESS-Set", "vless")
        s_vless["proxies"] = ["V1", "V2", "V3"]
        s_ex_one = cm.new_set(data, "AWG-One", "amneziawg")
        s_ex_one["proxies"] = ["A1"]
        s_ex_empty = cm.new_set(data, "AWG-Empty", "amneziawg")
        s_ex_empty["proxies"] = []

        # While in manual mode with persisted empty AWG exit_sets, ALL inactive managed cards must show ready=False
        st_empty = sm.normalize_system_tun({"enabled": True, "mode": "manual", "exit_sets": [s_ex_empty["id"]]})
        info_empty = cm.system_tun_mode_info(data, nodes, st_empty, slot=1)
        self.assertFalse(info_empty["modes"]["triple_vless_awg"]["ready"])
        self.assertFalse(info_empty["modes"]["triple_awg_awg"]["ready"])
        self.assertFalse(info_empty["modes"]["dual_awg_dual_awg"]["ready"])

        # While in triple_vless_awg with 1-key exit set, inactive dual_awg_dual_awg card must accurately show degraded
        # AND mention the fallback for VLESS-only entry_sets
        st_one = sm.normalize_system_tun({
            "enabled": True, "mode": "triple_vless_awg",
            "entry_sets": [s_vless["id"]], "exit_sets": [s_ex_one["id"]],
        })
        info_one = cm.system_tun_mode_info(data, nodes, st_one, slot=1)
        self.assertTrue(info_one["modes"]["triple_vless_awg"]["ready"])
        self.assertFalse(info_one["modes"]["triple_vless_awg"]["degraded"])
        self.assertTrue(info_one["modes"]["dual_awg_dual_awg"]["ready"])
        self.assertTrue(info_one["modes"]["dual_awg_dual_awg"]["degraded"])
        self.assertIn("выходов: 1 из 2", info_one["modes"]["dual_awg_dual_awg"]["note"])
        self.assertIn("AWG", info_one["modes"]["dual_awg_dual_awg"]["note"])

    def test_mode_info_excludes_other_chain_reserves_reserve_problem_and_watcher_hold(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=True, port=1081),
            _node("V2", "vless", "v2.example", running=True, port=1082),
            _node("A1", "amneziawg", "a1.example", running=True, port=1091),
            _node("A2", "amneziawg", "a2.example", running=True, port=1092, system_proxy=True),
            _node("A3", "amneziawg", "a3.example", running=True, port=1093),
        ]
        data = cm.empty()
        # Another chain actively reserves A1
        other = cm.new_chain(
            data,
            [
                {"kind": "proxy", "ref": "V1", "type": "vless"},
                {"kind": "proxy", "ref": "A1", "type": "amneziawg", "reserve": True, "pool": ["A1"]},
            ],
            name="Other",
        )
        self.assertIsNotNone(other)
        # Put A3 in an app subgroup so reserve_problem rejects A3 when apps is passed
        apps = {"instances": [{"name": "App1", "apps": [{"name": "Game", "subs": [{"proto": "amneziawg", "proxies": ["A3"]}]}]}]}

        # For Reserve 1 (not created yet): A1 reserved by Other, A2 is system_proxy, A3 in app subgroup -> 0 usable exits!
        r_info = cm.reserve_mode_info(data, nodes, slot=1, mode="triple_vless_awg", apps=apps)
        self.assertFalse(r_info["modes"]["triple_vless_awg"]["ready"])
        self.assertFalse(r_info["modes"]["triple_awg_awg"]["ready"])
        self.assertFalse(r_info["modes"]["dual_awg_dual_awg"]["ready"])

        # Without app binding on A3, A3 is free -> triple_vless_awg is ready (A3 exit),
        # while triple_awg_awg has A2 (entry-only, not reserved by Other) + A3 (exit) -> ready & degraded
        r_info_no_apps = cm.reserve_mode_info(data, nodes, slot=1, mode="triple_vless_awg")
        self.assertTrue(r_info_no_apps["modes"]["triple_vless_awg"]["ready"])

        # If A3 is on watcher_hold -> 0 usable exits again!
        with mock.patch.object(cm, "watcher_hold", side_effect=lambda s, *a, **k: "на паузе" if s == "A3" else ""):
            r_info_held = cm.reserve_mode_info(data, nodes, slot=1, mode="triple_vless_awg")
            self.assertFalse(r_info_held["modes"]["triple_vless_awg"]["ready"])
            st = sm.normalize_system_tun({"enabled": True, "mode": "triple_vless_awg"})
            self.assertTrue(cm.system_tun_problem(data, nodes, slot=1, setting=st))

    # ── 3. _apply_managed_chain_mode: no stealing, hold/problem filtering, healthy ranking, stability guard ──

    def test_apply_never_steals_other_reserved_awg_when_free_exits_empty(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=True, port=1081),
            _node("V2", "vless", "v2.example", running=True, port=1082),
            _node("A1", "amneziawg", "a1.example", running=True, port=1091),
            _node("A2", "amneziawg", "a2.example", running=True, port=1092),
        ]
        data = cm.empty()
        s_ex = cm.new_set(data, "Shared-AWG", "amneziawg")
        s_ex["proxies"] = ["A1"]

        # Main 1 claims A1
        c1, _ = cm.ensure_system_tun_chain(
            data, nodes, port=1888, enabled=True, slot=1, mode="triple_vless_awg", exit_sets=[s_ex["id"]],
        )
        self.assertEqual(c1["hops"][1]["ref"], "A1")

        # Main 2 asks for the same 1-key exit set: free_ex is EMPTY -> MUST NOT steal A1!
        c2 = cm.new_chain(data, [{"kind": "proxy", "ref": "V2", "type": "vless"}], name="Main2")
        c2["service"] = cm.SERVICE_SYSTEM_TUN_2
        hops_before = json.dumps(c2["hops"], sort_keys=True)
        changed = cm.apply_system_tun_mode(
            data, c2, nodes, mode="triple_vless_awg", exit_sets=[s_ex["id"]], slot=2,
        )
        self.assertFalse(changed)
        self.assertEqual(json.dumps(c2["hops"], sort_keys=True), hops_before)
        # Main 1 still owns A1 cleanly
        self.assertEqual(cm.reserved_sids(data, nodes).get("A1"), c1["id"])

    def test_apply_filters_watcher_hold_and_reserve_problem_and_drops_invalid_keep(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=True, healthy=True, port=1081),
            _node("V2", "vless", "v2.example", running=True, healthy=True, port=1082),
            _node("V3", "vless", "v3.example", running=True, healthy=True, port=1083),
            _node("A1", "amneziawg", "a1.example", running=True, port=1091, system_proxy=True),
            _node("A2", "amneziawg", "a2.example", running=True, port=1092),
            _node("A3", "amneziawg", "a3.example", running=True, port=1093),
        ]
        data = cm.empty()
        ch = cm.new_chain(
            data,
            [
                {"kind": "proxy", "ref": "V1", "type": "vless", "auto": True, "pool": ["V1"]},
                {"kind": "proxy", "ref": "A1", "type": "amneziawg", "reserve": True, "auto": True, "pool": ["A1"]},
            ],
            name="Main",
        )
        ch["service"] = cm.SERVICE_SYSTEM_TUN
        # Hold V1 and A2 via watcher_hold; A1 has reserve_problem (system_proxy=True) -> must pick V2/V3 & A3!
        with mock.patch.object(
            cm, "watcher_hold", side_effect=lambda s, *a, **k: "стоп-лист" if s in ("V1", "A2") else ""
        ):
            changed = cm.apply_system_tun_mode(data, ch, nodes, mode="triple_vless_awg", slot=1)
        self.assertTrue(changed)
        entries = [ch["hops"][0]["ref"]] + cm.hop_parallel_nodes(ch["hops"][0])
        self.assertNotIn("V1", entries)
        self.assertEqual(set(entries), {"V2", "V3"})
        self.assertEqual(ch["hops"][1]["ref"], "A3")

    def test_healthy_ranked_ahead_of_merely_running(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=True, healthy=False, port=1081),
            _node("V2", "vless", "v2.example", running=True, port=1082),  # running, unknown health
            _node("V3", "vless", "v3.example", running=True, healthy=True, port=1083),
            _node("V4", "vless", "v4.example", running=False, healthy=False, port=1084),
            _node("A1", "amneziawg", "a1.example", running=True, healthy=False, port=1091),
            _node("A2", "amneziawg", "a2.example", running=True, healthy=True, port=1092),
        ]
        picked = cm._pick_distinct_sids(["V1", "V2", "V3", "V4"], 3, nodes)
        self.assertEqual(picked, ["V3", "V2", "V1"])

        data = cm.empty()
        ch, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, slot=1, mode="triple_vless_awg")
        self.assertEqual(ch["hops"][0]["ref"], "V3")
        self.assertEqual(ch["hops"][1]["ref"], "A2")

    def test_stability_guard_protects_working_fallback_vless_ref_from_4s_tick_eviction(self):
        nodes = [
            _node("V1", "vless", "v1.example", running=True, healthy=False, port=1081),
            _node("V2", "vless", "v2.example", running=True, healthy=False, port=1082),
            _node("V3", "vless", "v3.example", running=True, healthy=False, port=1083),
            _node("V4", "vless", "v4.example", running=True, healthy=True, port=1084),
            _node("A1", "amneziawg", "a1.example", running=True, healthy=True, port=1091),
        ]
        data = cm.empty()
        # Only V1, V2, V3 are in direct_set; V4 is in fallback_vless
        cm.apply_direct_probe(data, {"V1": True, "V2": True, "V3": True}, nodes)
        sm.set_system_tun(enabled=True, port=1888, mode="triple_vless_awg")

        ch, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, slot=1, mode="triple_vless_awg")
        # Watcher rescued hop 0 onto working V4 (outside direct_set)
        ch["hops"][0]["ref"] = "V4"
        ch["hops"][0][cm.PARALLEL_KEY] = ["V1", "V2"]
        ch["hops"][0]["pool"] = ["V4", "V1", "V2", "V3"]

        # 4s tick runs apply_system_tun_mode -> MUST keep working V4 as hop0 ref!
        changed1 = cm.apply_system_tun_mode(data, ch, nodes, mode="triple_vless_awg", slot=1)
        self.assertEqual(ch["hops"][0]["ref"], "V4")
        self.assertEqual(len([ch["hops"][0]["ref"]] + cm.hop_parallel_nodes(ch["hops"][0])), 3)
        # Second 4s tick must be strictly idempotent (no churn)
        self.assertFalse(cm.apply_system_tun_mode(data, ch, nodes, mode="triple_vless_awg", slot=1))
        self.assertEqual(ch["hops"][0]["ref"], "V4")
        _ = changed1

        # Once V4 stops working (healthy=False) and V2 recovers (healthy=True), tick can switch back to direct_entry
        nodes[3]["healthy"] = False
        nodes[1]["healthy"] = True
        changed_recover = cm.apply_system_tun_mode(data, ch, nodes, mode="triple_vless_awg", slot=1)
        self.assertTrue(changed_recover)
        self.assertIn(ch["hops"][0]["ref"], {"V1", "V2", "V3"})
        self.assertEqual(ch["hops"][0]["ref"], "V2")

    # ── 4. _node_host server_key fallback & gui._system_tun_nodes server_key exposure ──

    def test_node_host_falls_back_to_server_key_for_dedup(self):
        self.assertEqual(cm._node_host({"sid": "N1", "server_key": "AaBbCc123456"}), "aabbcc123456")
        self.assertEqual(cm._node_host({"sid": "N2", "server_key": "vless://1.2.3.4:443"}), "1.2.3.4")
        # Explicit host still takes precedence over server_key
        self.assertEqual(cm._node_host({"host": "h1.example", "server_key": "abc123"}), "h1.example")

        # NODE_LIST-style rows (no host/server/url, only server_key) must still deduplicate same server!
        nodes = [
            _node("A1", "amneziawg", running=True, server_key="srv-aaa"),
            _node("A2", "amneziawg", running=True, server_key="srv-aaa"),
            _node("A3", "amneziawg", running=True, server_key="srv-bbb"),
            _node("A4", "amneziawg", running=True, server_key="srv-ccc"),
        ]
        picked = cm._pick_distinct_sids(["A1", "A2", "A3", "A4"], 3, nodes)
        self.assertEqual(picked, ["A1", "A3", "A4"])

    def test_gui_system_tun_nodes_exposes_server_key(self):
        import gui

        def _fake_inst(sid: str, port: int, url: str, running: bool = True):
            inst = mock.Mock()
            inst.cfg = {"sid": sid, "url": url, "tun_bypass": False}
            inst.running = running
            inst.get_listen.return_value = ("127.0.0.1", port)
            inst.get_display_name.return_value = sid
            return inst

        app = mock.Mock()
        app.instances = [
            _fake_inst("V1", 1081, "vless://u1@same.example:443?type=tcp#one"),
            _fake_inst("V2", 1082, "vless://u2@same.example:443?type=tcp#two"),
            _fake_inst("A1", 1091, _awg_url("other.example", 51830)),
        ]
        rows = gui.VlessApp._system_tun_nodes(app)
        by_sid = {r["sid"]: r for r in rows}
        self.assertTrue(by_sid["V1"]["server_key"])
        self.assertEqual(by_sid["V1"]["server_key"], by_sid["V2"]["server_key"])
        self.assertTrue(by_sid["A1"]["server_key"])
        self.assertNotEqual(by_sid["V1"]["server_key"], by_sid["A1"]["server_key"])
        # _node_host uses exposed server_key directly
        self.assertEqual(cm._node_host(by_sid["V1"]), by_sid["V1"]["server_key"])
        self.assertEqual(cm._node_host(by_sid["V1"]), cm._node_host(by_sid["V2"]))


if __name__ == "__main__":
    unittest.main()
