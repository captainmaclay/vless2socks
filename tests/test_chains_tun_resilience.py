"""Unit tests for Chains & System-TUN resilience fixes:

1. `shared_vless_converge` guards (`chains_shared_vless.py` & `chains_watcher.py`):
   - Blocks destructive `stop()+start()` convergence on healthy non-`units` Main/TUN chains
     (`reason="skip_destructive_on_main"`), both via `is_system_tun` and main/TUN port match.
   - Allows zero-downtime `converge_unit` convergence on `front/units` Main chains.
   - Enforces `SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S = 180.0` after auto-pick or restart.
   - Verifies target node liveness (`_is_target_node_healthy_for_converge`): skips missing,
     stopped, `transitioning`, paused/held, unhealthy, and rotation-dropped targets.
2. Cross-chain hop-1 failure correlation (`chains_watcher.py`):
   - Correlates `>= 2` distinct chains failing e2e / `выход не отвечает` on the same hop-1 `sid`
     within `HOP1_CORRELATED_FAIL_WINDOW_S = 30.0`.
   - Marks that hop-1 `sid` cooled down for `HOP1_SHARED_FAIL_COOLDOWN_S = 90.0` and triggers
     immediate auto-pick onto healthy alternative hop-1 bridges across affected chains.
3. Immediate reaction to `runtime/mods/chains/net_changed.ts` (`chains_watcher.py`):
   - Polls `mtime`/contents of `net_changed.ts` alongside `state.json` in chains `runtime_dir`.
   - Clears retry backoffs for Main/Reserve chains immediately and prioritizes probing/recovering
     the Main chain first in step ordering.
4. Capped exponential backoff for consecutive dead-exit loops (`chains_watcher.py`):
   - Preserves fast recovery for the first 3 failed cycles (`NODE_RESTART` + carrier failover),
     then backs off `15s -> 30s -> 60s -> 120s -> 300s -> 600s` (capped at
     `DEAD_CHAIN_RETRY_CAP_S = 600.0`) while skipping redundant `NODE_RESTART` calls.
   - Resets streak immediately on first `ok=True`, manual user restart/edit, or `net_changed.ts`.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import test_chains_mod as tcm  # noqa: E402 (puts mods/chains on sys.path)

import auto_rotation  # noqa: E402
import chains_failover  # noqa: E402
import chains_model  # noqa: E402
import chains_shared_vless  # noqa: E402
import chains_watcher  # noqa: E402

_PARALLEL0 = chains_watcher.PARALLEL


def setUpModule() -> None:
    chains_watcher.PARALLEL = False


def tearDownModule() -> None:
    chains_watcher.PARALLEL = _PARALLEL0


class _ResilienceBase(unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.rt_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()
        super().tearDown()

    def make_watcher(self, data: dict, nodes: list, urls: dict | None = None, *, port1: int = 1888):
        self.data = chains_model.normalize(data)
        self.host = tcm.FakeHost(list(nodes))
        self.host.urls = dict(urls or {})
        self.rt = tcm.FakeRuntime()
        self.clock = tcm.Clock()
        self.clock.now = 100.0
        self.logs: list[str] = []
        self.saved_states: list[dict] = []
        self.w = chains_watcher.Watcher(
            self.host,
            load=lambda: json.loads(json.dumps(self.data)),
            load_apps=lambda: {"apps": []},
            rt=self.rt,
            runtime_dir=lambda: self.rt_dir,
            save=self._save,
            save_state=lambda st: self.saved_states.append(json.loads(json.dumps(st))),
            load_state=lambda: {},
            notify=lambda _src: None,
            clock=self.clock,
            now_text=lambda: "2026-12-07T08:23:42",
            port_free=lambda _p: True,
            sleep=lambda _s: None,
            log=self.logs.append,
            system_tun_port=lambda: port1,
            parallel=False,
        )
        self.w._sync_system_tun = lambda _data, _nodes: None
        self.w.nodes = list(nodes)
        self.w._step_data = self.data
        return self.w

    def _save(self, data: dict) -> dict:
        self.data = chains_model.normalize(data)
        return self.data


class SharedVlessConvergeGuardTests(_ResilienceBase):
    def _make_main_and_reserve_data(self, *, main_service: bool = True, main_subs: bool = False,
                                    main_port: int = 1888):
        nodes = [
            tcm.node("Proxy-160", 1460, "vless-160", proto="vless", running=True),
            tcm.node("Proxy-314", 1514, "vless-314", proto="vless", running=True),
            tcm.node("Proxy-315", 1515, "vless-315", proto="vless", running=True),
            tcm.node("Proxy-240", 1340, "wg-exit-1", proto="wireguard", running=False),
            tcm.node("Proxy-241", 1341, "wg-exit-2", proto="wireguard", running=False),
        ]
        urls = {
            "Proxy-240": "wireguard://secret1@198.51.100.10:51820",
            "Proxy-241": "wireguard://secret2@198.51.100.11:51820",
        }
        d = chains_model.empty()
        pool = ["Proxy-160", "Proxy-314", "Proxy-315"]
        c_main = chains_model.new_chain(
            d,
            hops=[
                {"kind": "proxy", "ref": "Proxy-160", "auto": True, "pool": list(pool)},
                {"kind": "proxy", "ref": "Proxy-240"},
            ],
            name="Главный узел",
            auto=True,
        )
        c_main["port"] = main_port
        if main_service:
            c_main["service"] = chains_model.SERVICE_SYSTEM_TUN
        c_main["named"] = True
        if main_subs:
            c_main["unit"] = {"id": "unit-1", "port": 1907, "bridge_port": 0}
            c_main["subs"] = [
                {
                    "id": "unit-2",
                    "ref": "Proxy-315",
                    "port": 1908,
                    "bridge_port": 0,
                    "hop": {"kind": "proxy", "ref": "Proxy-315", "auto": True, "pool": list(pool)},
                }
            ]

        c_rsv = chains_model.new_chain(
            d,
            hops=[
                {"kind": "proxy", "ref": "Proxy-314", "auto": True, "pool": list(pool)},
                {"kind": "proxy", "ref": "Proxy-241"},
            ],
            name="Резервный узел",
            auto=True,
        )
        c_rsv["port"] = 1901
        c_rsv["reserve_node"] = True
        c_rsv["tun_bypass"] = True
        c_rsv["named"] = True
        norm = chains_model.normalize(d)
        if not main_service:
            chains_model.find(norm, c_main["id"])["port"] = main_port
        return norm, c_main["id"], c_rsv["id"], nodes, urls

    def _emit_reserve_signal(self, w: chains_watcher.Watcher, cid_rsv: str, sid: str, port: int, nodes: list) -> None:
        w._put(cid_rsv, running=True, ok=True, hops=[True, True], error="", via=port, ping_ms=25)
        w._shared_vless_signals(self.data, nodes)
        self.clock.now += 20.0
        emitted = w._shared_vless_signals(self.data, nodes)
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["sid"], sid)

    def test_destructive_converge_blocked_on_healthy_non_units_main_chain(self) -> None:
        self.assertEqual(chains_watcher.SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S, 180.0)
        self.assertEqual(chains_shared_vless.SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S, 180.0)

        for main_service, mport in ((True, 1888), (False, 1988)):
            with self.subTest(by_service_flag=main_service):
                d, cid_m, cid_rsv, nodes, urls = self._make_main_and_reserve_data(
                    main_service=main_service, main_port=mport
                )
                w = self.make_watcher(d, nodes, urls, port1=mport)
                if not main_service:
                    chains_model.find(self.data, cid_m)["port"] = mport
                self.rt.alive.update({1460: 30, 1514: 20, mport: 45, 1901: 40})
                w.sigs[cid_m] = "sig-main-keep"
                w._put(cid_m, running=True, ok=True, hops=[True, True], error="", via=1460, ping_ms=45)

                with mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
                     mock.patch.object(chains_model, "is_main_or_reserve",
                                       side_effect=lambda ch, p=mport: bool(
                                           ch and (ch.get("port") == p
                                                   or chains_model.is_system_tun(ch)
                                                   or chains_model.is_reserve_chain(ch))
                                       )), \
                     mock.patch.object(chains_model, "reserve_settings",
                                       return_value={"enabled": True, "stored": True, "default_all": False}):
                    self._emit_reserve_signal(w, cid_rsv, "Proxy-314", 1514, nodes)

                    ok_gate, why_gate = w.shared_vless.can_start_switch(
                        cid_m, "Proxy-314", self.clock(),
                        chain_e2e_ok=True, target_e2e_since=100.0,
                        is_main=True, destructive=True,
                    )
                    self.assertFalse(ok_gate)
                    self.assertEqual(why_gate, "skip_destructive_on_main")

                    res = w._shared_vless_converge(self.data, nodes, {"apps": []})
                    self.assertIsNone(res)
                    self.assertEqual(chains_model.find(self.data, cid_m)["hops"][0]["ref"], "Proxy-160")
                    self.assertEqual(w.sigs.get(cid_m), "sig-main-keep")
                    self.assertNotIn(cid_m, w._force)
                    self.assertTrue(any("reason=skip_destructive_on_main" in line for line in self.logs), self.logs)

    def test_zero_downtime_converge_allowed_on_front_units_main_chain(self) -> None:
        d, cid_m, cid_rsv, nodes, urls = self._make_main_and_reserve_data(main_service=True, main_subs=True)
        w = self.make_watcher(d, nodes, urls, port1=1888)
        self.rt.alive.update({1460: 30, 1514: 20, 1515: 25})

        # Simulate active running front/units runner for Main chain with zero-downtime standby switch
        fake_run = mock.MagicMock()
        fake_run.lock = chains_watcher.threading.RLock()
        fake_run.active = "unit-1"
        fake_run.order = ["unit-1", "unit-2"]
        act_health = chains_failover.UnitHealth("unit-1")
        act_health.ok = True
        act_health.kill = False
        act_health.ms = 35
        fake_unit = mock.MagicMock()
        fake_unit.ref = "Proxy-160"
        fake_run.health = {"unit-1": act_health}
        fake_run.units = {"unit-1": fake_unit}
        fake_run.chain = chains_model.find(self.data, cid_m)
        fake_run.nodes = list(nodes)
        w.units.runs[cid_m] = fake_run

        w._put(
            cid_m,
            running=True,
            ok=True,
            active="unit-1",
            units=[{"id": "unit-1", "ref": "Proxy-160", "active": True, "ok": True, "kill": False, "ms": 35}],
            error="",
        )

        with mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               return_value={"enabled": True, "stored": True, "default_all": False}), \
             mock.patch.object(w.units, "running", side_effect=lambda c: c == cid_m), \
             mock.patch.object(w.units, "converge_unit", return_value=(True, "converged_standby")) as m_conv:
            self._emit_reserve_signal(w, cid_rsv, "Proxy-314", 1514, nodes)
            res = w._shared_vless_converge(self.data, nodes, {"apps": []})

        self.assertIsNotNone(res)
        self.assertEqual(res["cid"], cid_m)
        self.assertEqual(res["target_sid"], "Proxy-314")
        self.assertEqual(res["how"], "converged_standby")
        m_conv.assert_called_once()

    def test_post_autopick_cooldown_blocks_churn_at_27s_and_allows_after_180s(self) -> None:
        d, cid_m, cid_rsv, nodes, urls = self._make_main_and_reserve_data(main_service=True)
        w = self.make_watcher(d, nodes, urls, port1=1888)
        self.rt.alive.update({1460: 20, 1514: 30, 1515: 25})

        # Main is stable on Proxy-160; Reserve 1 just auto-picked Proxy-315 at t=100.0
        w._put(cid_m, running=True, ok=True, hops=[True, True], error="", via=1460, ping_ms=20)
        w._set_hop_ref(cid_rsv, 0, "Proxy-315", self.data)
        w._put(cid_rsv, running=True, ok=True, hops=[True, True], error="", via=1515, ping_ms=30)

        with mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               return_value={"enabled": True, "stored": True, "default_all": False}):
            # Arm Proxy-160 as an eligible convergence source since t=100.0
            w.shared_vless.note_subchain_switch(cid_m, "sub-1", "Proxy-160", now=100.0)

            # 27s after Reserve 1's auto-pick (< 180s cooldown): convergence MUST be blocked!
            self.clock.now = 127.0
            ok_gate, why_gate = w.shared_vless.can_start_switch(
                cid_rsv, "Proxy-160", self.clock(),
                chain_e2e_ok=True, target_e2e_since=100.0, is_main=False,
            )
            self.assertFalse(ok_gate)
            self.assertEqual(why_gate, "post_pick_cooldown")
            self.assertIsNone(w._shared_vless_converge(self.data, nodes, {"apps": []}))
            self.assertEqual(chains_model.find(self.data, cid_rsv)["hops"][0]["ref"], "Proxy-315")

            # After 180s post-pick cooldown expires (t=285.0): convergence succeeds!
            self.clock.now = 285.0
            res = w._shared_vless_converge(self.data, nodes, {"apps": []})
            self.assertIsNotNone(res)
            self.assertEqual(res["cid"], cid_rsv)
            self.assertEqual(res["target_sid"], "Proxy-160")
            self.assertEqual(chains_model.find(self.data, cid_rsv)["hops"][0]["ref"], "Proxy-160")

    def test_target_liveness_check_rejects_transitioning_stopped_held_and_rotation_dropped(self) -> None:
        d, cid_m, cid_rsv, nodes, urls = self._make_main_and_reserve_data(main_service=True)
        w = self.make_watcher(d, nodes, urls, port1=1888)
        self.rt.alive.update({1460: 25, 1514: 20, 1515: 25})

        # 1. Missing node
        self.assertFalse(w._is_target_node_healthy_for_converge("Proxy-999", nodes))
        # 2. Stopped node
        stopped_nodes = [dict(n, running=False) if n["sid"] == "Proxy-314" else dict(n) for n in nodes]
        self.assertFalse(w._is_target_node_healthy_for_converge("Proxy-314", stopped_nodes))
        # 3. Transitioning node
        trans_nodes = [dict(n, transitioning=True) if n["sid"] == "Proxy-314" else dict(n) for n in nodes]
        self.assertFalse(w._is_target_node_healthy_for_converge("Proxy-314", trans_nodes))
        # 4. Unhealthy / rotation-dropped flag on node
        unhealthy_nodes = [dict(n, healthy=False) if n["sid"] == "Proxy-314" else dict(n) for n in nodes]
        self.assertFalse(w._is_target_node_healthy_for_converge("Proxy-314", unhealthy_nodes))
        dropped_flag_nodes = [dict(n, rotation_dropped=True) if n["sid"] == "Proxy-314" else dict(n) for n in nodes]
        self.assertFalse(w._is_target_node_healthy_for_converge("Proxy-314", dropped_flag_nodes))
        # 5. Watcher hold / pause
        with mock.patch.object(chains_model, "watcher_hold",
                               side_effect=lambda sid: "paused" if sid == "Proxy-314" else ""):
            self.assertFalse(w._is_target_node_healthy_for_converge("Proxy-314", nodes))
        # 6. Auto-Rotation dropped state (`started` contains Proxy-314, `scopes` active members empty)
        rot_state = auto_rotation.RotationState({"started": ["Proxy-314"], "scopes": {"": {"members": {}, "pending": {}}}})
        with mock.patch.object(auto_rotation, "is_enabled", return_value=True), \
             mock.patch.object(auto_rotation, "_STATE", rot_state):
            self.assertFalse(w._is_target_node_healthy_for_converge("Proxy-314", nodes))
        # 7. Healthy running node passes
        self.assertTrue(w._is_target_node_healthy_for_converge("Proxy-314", nodes))

        # End-to-end: Reserve 1 will NOT converge onto Main's armed Proxy-160 if Proxy-160 became transitioning/dropped
        w._put(cid_m, running=True, ok=True, hops=[True, True], error="", via=1460, ping_ms=20)
        w._put(cid_rsv, running=True, ok=True, hops=[True, True], error="", via=1514, ping_ms=30)
        with mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               return_value={"enabled": True, "stored": True, "default_all": False}):
            w.shared_vless.note_subchain_switch(cid_m, "sub-1", "Proxy-160", now=80.0)
            self.clock.now = 100.0
            nodes_160_trans = [dict(n, transitioning=True) if n["sid"] == "Proxy-160" else dict(n) for n in nodes]
            self.assertIsNone(w._shared_vless_converge(self.data, nodes_160_trans, {"apps": []}))
            self.assertEqual(chains_model.find(self.data, cid_rsv)["hops"][0]["ref"], "Proxy-314")
            ok_u, how_u = w.units.converge_unit(cid_rsv, "Proxy-160", 1460, nodes_160_trans, {"apps": []}, self.data)
            self.assertEqual((ok_u, how_u), (False, "target_unhealthy"))

    def test_post_restart_cooldown_blocks_converge_after_process_restart(self) -> None:
        d, cid_m, cid_rsv, nodes, urls = self._make_main_and_reserve_data(main_service=True)
        w = self.make_watcher(d, nodes, urls, port1=1888)
        self.rt.alive.update({1460: 20, 1514: 30, 1888: 40, 1901: 45})

        with mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(chains_model, "system_tun_problem", return_value=""), \
             mock.patch.object(chains_model, "parallel_nodes_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               return_value={"enabled": True, "stored": True, "default_all": False}):
            # Initial clean start at t=100.0
            self.clock.now = 100.0
            w.step()
            # Simulate process restart of Reserve 1 at t=200.0
            self.clock.now = 200.0
            w.restart_chains([cid_rsv], why="reason=test_restart")
            w.step()

            # Arm Main's Proxy-160 as convergence target since t=150.0
            w.shared_vless.note_subchain_switch(cid_m, "unit-2", "Proxy-160", now=150.0)

            # 27s after restart (< 180s): blocked by post_pick_cooldown!
            self.clock.now = 227.0
            self.assertIsNone(w._shared_vless_converge(self.data, nodes, {"apps": []}))
            self.assertEqual(chains_model.find(self.data, cid_rsv)["hops"][0]["ref"], "Proxy-314")

            # After 180s cooldown elapses (t=385.0): convergence succeeds!
            self.clock.now = 385.0
            res = w._shared_vless_converge(self.data, nodes, {"apps": []})
            self.assertIsNotNone(res)
            self.assertEqual(res["cid"], cid_rsv)
            self.assertEqual(res["target_sid"], "Proxy-160")


class Hop1FailureCorrelationTests(_ResilienceBase):
    def test_correlated_hop1_failure_across_two_chains_cools_down_and_autopicks_alternative(self) -> None:
        self.assertEqual(chains_watcher.HOP1_CORRELATED_FAIL_WINDOW_S, 30.0)
        self.assertEqual(chains_watcher.HOP1_SHARED_FAIL_COOLDOWN_S, 90.0)

        nodes = [
            tcm.node("Proxy-334", 1184, "vless-broken-up", proto="vless", running=True),
            tcm.node("Proxy-160", 1460, "vless-good-a", proto="vless", running=True),
            tcm.node("Proxy-161", 1461, "vless-good-b", proto="vless", running=True),
            tcm.node("Proxy-240", 1340, "wg-exit-a", proto="wireguard", running=False),
            tcm.node("Proxy-241", 1341, "wg-exit-b", proto="wireguard", running=False),
        ]
        urls = {
            "Proxy-240": "wireguard://keyA@198.51.100.20:51820",
            "Proxy-241": "wireguard://keyB@198.51.100.21:51820",
        }
        d = chains_model.empty()
        c22 = chains_model.new_chain(
            d,
            hops=[
                {"kind": "proxy", "ref": "Proxy-334", "auto": True, "pool": ["Proxy-334", "Proxy-160"]},
                {"kind": "proxy", "ref": "Proxy-240"},
            ],
            name="Главный узел",
            auto=True,
        )
        c22["port"] = 1888
        c22["service"] = chains_model.SERVICE_SYSTEM_TUN
        c22["named"] = True

        c30 = chains_model.new_chain(
            d,
            hops=[
                {"kind": "proxy", "ref": "Proxy-334", "auto": True, "pool": ["Proxy-334", "Proxy-161"]},
                {"kind": "proxy", "ref": "Proxy-241"},
            ],
            name="Резервный узел",
            auto=True,
        )
        c30["port"] = 1930
        c30["reserve_node"] = True
        c30["tun_bypass"] = True
        c30["named"] = True

        w = self.make_watcher(d, nodes, urls, port1=1888)
        cid22, cid30 = c22["id"], c30["id"]

        # Proxy-334 (:1184) answers local TCP probes superficially (even faster ping=5ms than 160/161!),
        # while hop 2 / full chain probes (1888, 1930) fail with "выход не отвечает".
        self.rt.alive = {1184: 5, 1460: 25, 1461: 30}
        self.rt.hop_alive = {0: 10}  # hop-0 probe answers, hop-1 exit probe fails!

        # Start both chains cleanly first, then drop their exit connectivity
        self.rt.alive[1888] = 40
        self.rt.alive[1930] = 45
        with mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(chains_model, "system_tun_problem", return_value=""), \
             mock.patch.object(chains_model, "parallel_nodes_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               return_value={"enabled": True, "stored": True, "default_all": False}):
            w.step()
            self.assertTrue(w.state_of(cid22)["ok"])
            self.assertTrue(w.state_of(cid30)["ok"])

            # Outage starts at t=200.0: c22 fails first with "выход не отвечает", 3s later c30 also fails on Proxy-334
            self.rt.alive.pop(1888, None)
            self.rt.alive.pop(1930, None)
            self.clock.now = 200.0
            w._check(cid22, chains_model.find(self.data, cid22), via=1184, restarted=False)
            self.assertFalse(w._is_hop1_cooled_down("Proxy-334"))

            self.clock.now = 203.0  # +3s (inside 30s correlation window!)
            w._check(cid30, chains_model.find(self.data, cid30), via=1184, restarted=False)

        # Correlation fired: Proxy-334 is cooled down for 90s AND both chains auto-picked off Proxy-334!
        self.assertTrue(w._is_hop1_cooled_down("Proxy-334"))
        self.assertEqual(chains_model.find(self.data, cid30)["hops"][0]["ref"], "Proxy-161")
        self.assertEqual(chains_model.find(self.data, cid22)["hops"][0]["ref"], "Proxy-160")
        self.assertIn(cid30, w._force)
        self.assertIn(cid22, w._force)
        self.assertNotIn(cid22, w._retry_at)
        self.assertNotIn(cid30, w._retry_at)

        # Third chain repicking during the 90s cooldown skips Proxy-334 despite its lower 5ms local ping
        c31 = chains_model.new_chain(
            self.data,
            hops=[
                {"kind": "proxy", "ref": "Proxy-240", "auto": True, "pool": ["Proxy-334", "Proxy-161"]},
            ],
            name="Chain-31",
            auto=True,
        )
        self._save(self.data)
        # Release Proxy-161 claim temporarily to verify _repick_hop1 ranking between Proxy-334 (5ms, cooled) & Proxy-161 (30ms)
        w.bridges.release(cid30)
        picked_port = w._repick_hop1(self.data, chains_model.find(self.data, c31["id"]), nodes, {"apps": []})
        self.assertEqual(picked_port, 1461)
        self.assertEqual(chains_model.find(self.data, c31["id"])["hops"][0]["ref"], "Proxy-161")

        # After 90s cooldown expires, Proxy-334 is no longer marked cooled down
        self.clock.now = 203.0 + chains_watcher.HOP1_SHARED_FAIL_COOLDOWN_S + 1.0
        self.assertFalse(w._is_hop1_cooled_down("Proxy-334"))

    def test_failures_outside_correlation_window_do_not_cool_down_hop1(self) -> None:
        nodes = [tcm.node("Proxy-334", 1184, "v334", proto="vless", running=True)]
        d = chains_model.empty()
        w = self.make_watcher(d, nodes)

        self.clock.now = 100.0
        corr1, _ = w._record_hop1_e2e_failure("chain-a", "Proxy-334")
        self.assertFalse(corr1)

        self.clock.now = 100.0 + chains_watcher.HOP1_CORRELATED_FAIL_WINDOW_S + 5.0
        corr2, _ = w._record_hop1_e2e_failure("chain-b", "Proxy-334")
        self.assertFalse(corr2)
        self.assertFalse(w._is_hop1_cooled_down("Proxy-334"))


class NetChangedSignalTests(_ResilienceBase):
    def test_net_changed_ts_clears_main_reserve_backoffs_and_prioritizes_main_first(self) -> None:
        nodes = [
            tcm.node("Proxy-1", 1401, "v1", proto="vless", running=True),
            tcm.node("Proxy-2", 1402, "v2", proto="vless", running=True),
            tcm.node("Proxy-3", 1403, "v3", proto="vless", running=True),
        ]
        d = chains_model.empty()
        # Intentionally place ordinary chain FIRST, Reserve SECOND, and Main LAST in data["chains"]!
        c_ord = chains_model.new_chain(
            d, hops=[{"kind": "proxy", "ref": "Proxy-1"}], name="Ordinary", auto=True
        )
        c_ord["port"] = 1910
        c_ord["named"] = True

        c_rsv = chains_model.new_chain(
            d, hops=[{"kind": "proxy", "ref": "Proxy-2"}], name="Резервный узел", auto=True
        )
        c_rsv["port"] = 1911
        c_rsv["reserve_node"] = True
        c_rsv["tun_bypass"] = True
        c_rsv["named"] = True

        c_main = chains_model.new_chain(
            d, hops=[{"kind": "proxy", "ref": "Proxy-3"}], name="Главный узел", auto=True
        )
        c_main["port"] = 1888
        c_main["service"] = chains_model.SERVICE_SYSTEM_TUN
        c_main["named"] = True

        w = self.make_watcher(d, nodes, port1=1888)
        cid_ord, cid_rsv, cid_main = c_ord["id"], c_rsv["id"], c_main["id"]

        # Put all 3 chains in deep retry backoff (simulating post-outage wait)
        self.clock.now = 500.0
        w._retry_at[cid_ord] = 800.0
        w._retry_at[cid_rsv] = 800.0
        w._retry_at[cid_main] = 800.0
        w._fails[cid_ord] = 3
        w._fails[cid_rsv] = 3
        w._fails[cid_main] = 3

        # Network is now reachable on the new Wi-Fi
        self.rt.alive = {1401: 30, 1402: 25, 1403: 20, 1910: 40, 1911: 35, 1888: 30}

        keep_order: list[str] = []
        orig_keep_one = w._keep_one

        def tracked_keep_one(data_arg, cid_arg, nodes_arg, apps_arg):
            keep_order.append(cid_arg)
            return orig_keep_one(data_arg, cid_arg, nodes_arg, apps_arg)

        w._keep_one = tracked_keep_one

        # Write physical network-change signal to runtime/mods/chains/net_changed.ts
        net_ts_path = self.rt_dir / "net_changed.ts"
        net_ts_path.write_text("1733559766.125\n", encoding="utf-8")

        with mock.patch.object(chains_model, "system_tun_problem", return_value=""), \
             mock.patch.object(chains_model, "parallel_nodes_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               return_value={"enabled": True, "stored": True, "default_all": False}):
            w.step()

        # 1. Main & Reserve backoffs were cleared immediately and both recovered to ok=True
        self.assertNotIn(cid_main, w._retry_at)
        self.assertNotIn(cid_rsv, w._retry_at)
        self.assertTrue(w.state_of(cid_main)["ok"])
        self.assertTrue(w.state_of(cid_rsv)["ok"])
        # Ordinary chain was NOT in dead-exit streak and still had _retry_at=800 > 500, so stayed backed off
        self.assertEqual(w._retry_at.get(cid_ord), 800.0)

        # 2. Main chain was probed/kept FIRST in step ordering (ahead of Reserve and Ordinary!),
        # and state.json was stored immediately after Main recovered!
        self.assertEqual(keep_order[0], cid_main, f"Main must run first on net_changed, got {keep_order}")
        self.assertEqual(keep_order[1], cid_rsv)
        self.assertGreaterEqual(len(self.saved_states), 2, "Main recovery must store state immediately before rest_jobs")
        self.assertTrue(self.saved_states[0][cid_main]["ok"])
        self.assertTrue(any("reason=net_changed" in line for line in self.logs), self.logs)

        # 3. Unchanged net_changed.ts on next step does NOT re-fire net_changed
        log_count_before = sum(1 for line in self.logs if "reason=net_changed" in line)
        with mock.patch.object(chains_model, "system_tun_problem", return_value=""), \
             mock.patch.object(chains_model, "parallel_nodes_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               return_value={"enabled": True, "stored": True, "default_all": False}):
            w.step()
        log_count_after = sum(1 for line in self.logs if "reason=net_changed" in line)
        self.assertEqual(log_count_after, log_count_before)


class DeadExitExponentialBackoffTests(_ResilienceBase):
    def _make_dead_exit_watcher(self):
        nodes = [
            tcm.node("Proxy-305", 1099, "awg-dead-exit", proto="amneziawg", running=True),
        ]
        urls = {
            "Proxy-305": (
                "amneziawg://AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=@198.51.100.99:51820"
                "?publickey=BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=&address=10.8.0.2/32"
            ),
        }
        d = chains_model.empty()
        c_main = chains_model.new_chain(
            d, hops=[{"kind": "proxy", "ref": "Proxy-305"}], name="Главный узел", auto=True
        )
        c_main["port"] = 1888
        c_main["service"] = chains_model.SERVICE_SYSTEM_TUN
        c_main["named"] = True

        # chain-21: bridgeless On-Bridge chain (@main -> Proxy-305 :1099 exit node)
        c21 = {
            "id": "chain-21",
            "name": "On-Bridge: awg-dead-exit",
            "named": True,
            "auto": True,
            "port": 1921,
            "bridge_port": 2021,
            "service": chains_model.SERVICE_ONBRIDGE,
            "node": "Proxy-305",
            "node_hop": 1,
            "exit_node": True,
            "hops": [
                {"kind": "proxy", "ref": "@main"},
                {"kind": "proxy", "ref": "Proxy-305"},
            ],
        }
        d["chains"].append(c21)
        w = self.make_watcher(d, nodes, urls, port1=1888)
        return w, "chain-21"

    def test_exponential_backoff_on_dead_exit_skips_redundant_node_restarts_and_resets_on_ok(self) -> None:
        self.assertEqual(chains_watcher.DEAD_CHAIN_RETRY_CAP_S, 600.0)
        w, cid = self._make_dead_exit_watcher()
        chain = chains_model.find(self.data, cid)

        # Simulate running chain-21 where @main (probe port 60001) is alive,
        # while exit Proxy-305 (probe port 60002 & chain port 1921) is permanently dead.
        exit_alive = [False]

        def fake_probe(port: int, timeout: float = 8.0, hosts: tuple = ()):
            if int(port) in (1888, 60001):
                return True, 35
            if int(port) in (1921, 60002):
                return (True, 80) if exit_alive[0] else (False, None)
            return False, None

        self.rt.probe = fake_probe
        proc = self.rt.ChainProcess(cid, self.rt_dir)
        proc.start({"inbounds": [], "outbounds": []})
        w.procs[cid] = proc
        w.sigs[cid] = "sig-c21"
        w.probe_ports[cid] = [60001, 60002]

        restarts: list[int] = []
        self.host.node_restart = lambda p: (restarts.append(int(p)) or {"ok": True})

        # Cycles 1..3: fast recovery window (15s retry; fast NODE_RESTART up to NODE_FAST_RESTART_MAX=2)
        fast_delays: list[float] = []
        for _ in range(3):
            self.clock.now += 25.0
            w._check(cid, chain, via=1888, restarted=False)
            fast_delays.append(w._retry_at[cid] - self.clock.now)
        self.assertEqual(fast_delays, [15.0, 15.0, 15.0])
        self.assertEqual(len(restarts), chains_watcher.NODE_FAST_RESTART_MAX)

        # Cycles 4..10: capped exponential backoff 15 -> 30 -> 60 -> 120 -> 300 -> 600 -> 600,
        # and ZERO redundant NODE_RESTART calls!
        restarts_before_deep = len(restarts)
        exp_delays: list[float] = []
        for _ in range(7):
            self.clock.now = w._retry_at[cid] + 25.0
            w._check(cid, chain, via=1888, restarted=False)
            exp_delays.append(w._retry_at[cid] - self.clock.now)

        self.assertEqual(exp_delays, [15.0, 30.0, 60.0, 120.0, 300.0, 600.0, 600.0])
        self.assertEqual(len(restarts), restarts_before_deep, "No redundant NODE_RESTART in deep dead-exit backoff")
        self.assertEqual(w.sigs.get(cid), "sig-c21", "Running chain xray is not torn down in deep dead-exit backoff")

        # Exit recovers -> first ok=True immediately resets streak, backoff, and fast-restart counter!
        exit_alive[0] = True
        self.clock.now = w._retry_at[cid] + 1.0
        w._check(cid, chain, via=1888, restarted=False)
        self.assertTrue(w.state_of(cid)["ok"])
        self.assertNotIn(cid, w._retry_at)
        self.assertEqual(w._dead_exit_streak.get(cid, 0), 0)

        # Subsequent fresh failure starts back at fast recovery (15s + fast NODE_RESTART allowed again)
        exit_alive[0] = False
        self.clock.now += 30.0
        w._check(cid, chain, via=1888, restarted=False)
        self.assertEqual(w._retry_at[cid] - self.clock.now, 15.0)
        self.assertEqual(len(restarts), restarts_before_deep + 1)

    def test_dead_exit_streak_resets_on_manual_restart_user_edit_and_net_changed(self) -> None:
        w, cid = self._make_dead_exit_watcher()
        chain = chains_model.find(self.data, cid)
        self.rt.probe = lambda port, timeout=8.0, hosts=(): (True, 30) if int(port) == 60001 else (False, None)
        proc = self.rt.ChainProcess(cid, self.rt_dir)
        proc.start({"inbounds": [], "outbounds": []})
        w.procs[cid] = proc
        w.probe_ports[cid] = [60001, 60002]

        # Drive into deep backoff (streak = 6 -> 60s)
        for _ in range(6):
            self.clock.now += 100.0
            w._check(cid, chain, via=1888, restarted=False)
        self.assertEqual(w._dead_exit_streak.get(cid), 6)
        self.assertEqual(w._retry_at[cid] - self.clock.now, 60.0)

        # 1) Manual restart resets streak immediately
        w.manual_start(cid)
        self.assertEqual(w._dead_exit_streak.get(cid, 0), 0)
        self.assertNotIn(cid, w._retry_at)

        # Drive into deep backoff again, then test user edit of chain hops
        for _ in range(5):
            self.clock.now += 100.0
            w._check(cid, chain, via=1888, restarted=False)
        self.assertEqual(w._dead_exit_streak.get(cid), 5)
        edited = json.loads(json.dumps(chain))
        edited["hops"][0]["parallel"] = ["@reserve"]
        w._check_user_edit_streak_reset(cid, edited)
        self.assertEqual(w._dead_exit_streak.get(cid, 0), 0)
        self.assertNotIn(cid, w._retry_at)

        # Drive into deep backoff again, then test physical network change (`net_changed.ts`)
        for _ in range(5):
            self.clock.now += 100.0
            w._check(cid, chain, via=1888, restarted=False)
        self.assertEqual(w._dead_exit_streak.get(cid), 5)
        (self.rt_dir / "net_changed.ts").write_text("1733560000.5\n", encoding="utf-8")
        self.assertTrue(w._poll_net_changed(self.data))
        self.assertEqual(w._dead_exit_streak.get(cid, 0), 0)
        self.assertNotIn(cid, w._retry_at)

    def test_full_step_loop_skips_exit_node_restarts_in_deep_backoff(self) -> None:
        w, cid = self._make_dead_exit_watcher()
        # Main is healthy on :1888; chain-21 (:1921) has dead exit Proxy-305 (:1099)
        self.rt.probe = lambda port, timeout=8.0, hosts=(): (
            (True, 25) if int(port) not in (1921, 1099) and self.rt.probe_hop.get(int(port)) != 1 else (False, None)
        )
        restarts: list[int] = []
        self.host.node_restart = lambda p: (restarts.append(int(p)) or {"ok": True})

        with mock.patch.object(chains_model, "system_tun_on", return_value=True), \
             mock.patch.object(chains_model, "system_tun_problem", return_value=""), \
             mock.patch.object(chains_model, "chains_main_port", return_value=1888):
            # Run 3 initial fast-recovery steps
            for _ in range(3):
                w.step()
                self.clock.now = w._retry_at[cid] + 25.0

            restarts_after_fast = len(restarts)
            # Steps 4..9: exponential backoff 15 -> 30 -> 60 -> 120 -> 300 -> 600 and ZERO additional NODE_RESTARTs
            step_delays: list[float] = []
            for _ in range(6):
                t_before = self.clock.now
                w.step()
                step_delays.append(w._retry_at[cid] - t_before)
                self.clock.now = w._retry_at[cid] + 1.0

            self.assertEqual(step_delays, [15.0, 30.0, 60.0, 120.0, 300.0, 600.0])
            self.assertEqual(len(restarts), restarts_after_fast)


if __name__ == "__main__":
    unittest.main()
