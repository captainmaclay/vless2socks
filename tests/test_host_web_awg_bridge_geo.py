"""Tests for per-chain allow_ru_by (⚙ setting), all-hops RU/BY geo check, WARP exemption, and exact bridge rejection reasons."""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
MOD_CHAINS = os.path.join(ROOT, "mods", "chains")
if MOD_CHAINS not in sys.path:
    sys.path.insert(0, MOD_CHAINS)

import chains_failover  # noqa: E402
import chains_model  # noqa: E402
import chains_units  # noqa: E402


def _node(sid: str, port: int, *, proto: str = "vless", ip: str = "1.2.3.4", country: str = "Germany",
          flag: str = "🇩🇪", running: bool = True, url: str = "", system_proxy: bool = False) -> dict:
    return {
        "sid": sid,
        "name": sid,
        "proto": proto,
        "port": port,
        "listen": f"127.0.0.1:{port}",
        "running": running,
        "healthy": running,
        "ip": ip,
        "ip_shown": ip,
        "country": country,
        "flag": flag,
        "url": url,
        "system_proxy": system_proxy,
    }


def _px(sid: str, *, proto: str = "vless", auto: bool = False, pool=None, sets=None, lock: bool = False) -> dict:
    h = {"kind": "proxy", "ref": sid, "type": proto}
    if auto:
        h["auto"] = True
    if pool is not None:
        h["pool"] = list(pool)
    if sets is not None:
        h["sets"] = list(sets)
        if sets:
            h["set"] = sets[0]
    if lock:
        h["lock"] = True
    return h


class WarpAndBridgeGeoTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(chains_model, "watcher_hold", lambda sid, now=None: "")
        p.start()
        self.addCleanup(p.stop)

    def test_is_cloudflare_warp_detection(self):
        self.assertTrue(chains_model.is_cloudflare_warp({"ip": "104.28.198.244"}))
        self.assertTrue(chains_model.is_cloudflare_warp({"ip_shown": "104.28.0.1"}))
        self.assertTrue(chains_model.is_cloudflare_warp({"ip": "2a09:bac5:5152:2369::387:39"}))
        self.assertTrue(chains_model.is_cloudflare_warp({
            "ip": "",
            "url": "amneziawg://sec@8.35.211.1:2506?pbk=bmXOC%2BF1FxEMF9dyiK2H5%2F1SUtzH0JuVo51h2wPfgyo%3D",
        }))
        self.assertFalse(chains_model.is_cloudflare_warp({"ip": "193.233.48.175", "country": "Russia", "flag": "🇷🇺"}))
        self.assertFalse(chains_model.is_cloudflare_warp({"ip": "not-an-ip"}))
        self.assertFalse(chains_model.is_cloudflare_warp(None))

    def test_unit_bridge_unfit_wording_applies_to_all_nodes_including_warp_ru_by(self):
        warp_ru = _node("Proxy-341", 1307, proto="amneziawg", ip="104.28.198.244", country="Russia", flag="🇷🇺")
        warp_by = _node("Proxy-342", 1308, proto="amneziawg", ip="2a09:bac5::1", country="Belarus", flag="🇧🇾")
        warp_nl = _node("Proxy-343", 1309, proto="amneziawg", ip="104.28.198.245", country="Netherlands", flag="🇳🇱")
        ru_vps = _node("Proxy-62", 1134, proto="vless", ip="193.233.48.175", country="Russia", flag="🇷🇺")

        self.assertIn("IP Russia", chains_model.unit_bridge_unfit(warp_ru))
        self.assertIn("IP Russia", chains_model.blocked_country(warp_ru))
        self.assertIn("IP Belarus", chains_model.unit_bridge_unfit(warp_by))
        self.assertIn("IP Belarus", chains_model.blocked_country(warp_by))
        self.assertEqual(chains_model.unit_bridge_unfit(warp_nl), "")
        self.assertEqual(chains_model.blocked_country(warp_nl), "")
        self.assertEqual(chains_model.unit_bridge_unfit(warp_ru, {"id": "chain-1", "allow_ru_by": True}), "")

        msg = chains_model.unit_bridge_unfit(ru_vps)
        self.assertIn("IP Russia", msg)
        self.assertIn("узлы из России и Беларуси запрещены", msg)
        self.assertNotIn("мост отказоустойчивости", msg)
        # Per-chain allow_ru_by=True overrides unit_bridge_unfit
        self.assertEqual(chains_model.unit_bridge_unfit(ru_vps, {"id": "chain-1", "allow_ru_by": True}), "")

    def test_per_chain_allow_ru_by_controls_all_hops_and_persists_in_normalize(self):
        warp = _node("Proxy-341", 1307, proto="amneziawg", ip="104.28.198.244", country="Russia", flag="🇷🇺")
        nl = _node("Proxy-298", 1338, proto="amneziawg", ip="89.105.214.203", country="Netherlands", flag="🇳🇱")
        ru_vless = _node("Proxy-62", 1134, proto="vless", ip="193.233.48.175", country="Russia", flag="🇷🇺")
        by_vless = _node("Proxy-16", 1090, proto="vless", ip="176.124.212.123", country="Belarus", flag="🇧🇾")
        de_bridge = _node("Proxy-34", 1107, proto="vless", ip="45.141.79.192", country="Germany", flag="🇩🇪")
        de_exit = _node("Proxy-33", 1106, proto="vless", ip="45.141.79.191", country="Germany", flag="🇩🇪")
        nodes = [warp, nl, ru_vless, by_vless, de_bridge, de_exit]

        ch = {
            "id": "chain-22",
            "name": "Главный узел",
            "port": 1900,
            "hops": [
                _px("Proxy-62", proto="vless", auto=True, pool=["Proxy-62", "Proxy-34"], sets=["set-13"]),
                _px("Proxy-33", proto="vless", auto=True, pool=["Proxy-33", "Proxy-16"]),
            ],
            "unit": {"id": "unit-7", "port": 1924, "bridge_port": 0},
            "subs": [{
                "id": "unit-4",
                "ref": "Proxy-298",
                "port": 1920,
                "bridge_port": 0,
                "hop": _px("Proxy-298", proto="amneziawg", auto=True, pool=["Proxy-298", "Proxy-341"], sets=["all:amneziawg"]),
            }],
        }
        data = {
            "version": 1,
            "counter": 22,
            "sets": [
                {"id": "set-13", "name": "ru_bridge", "type": "vless", "types": ["vless"], "proxies": ["Proxy-62", "Proxy-34"]},
            ],
            "chains": [ch],
        }

        # Default (allow_ru_by=False): RU/BY blocked on EVERY hop (hop 0 bridge, hop 1 exit, parallel)
        self.assertFalse(chains_model.allow_ru_by(ch))
        p0 = {c["sid"]: c["why"] for c in chains_model.pool_candidates(ch, 0, nodes=nodes, data=data)}
        p1 = {c["sid"]: c["why"] for c in chains_model.pool_candidates(ch, 1, nodes=nodes, data=data)}
        self.assertIn("IP Russia", p0["Proxy-62"])
        self.assertEqual(p0["Proxy-34"], "")
        self.assertIn("IP Belarus", p1["Proxy-16"])
        self.assertEqual(p1["Proxy-33"], "")
        self.assertIn("IP Belarus", chains_model.parallel_candidate_problem(ch, 1, "Proxy-16", nodes=nodes, front=True, enabled=True))

        # bridge_pool excludes Proxy-62 while allow_ru_by=False, and bridge_reject_reason explains why
        self.assertEqual([c["sid"] for c in chains_failover.bridge_pool(ch, nodes, data=data, uid="unit-7")], ["Proxy-34"])
        self.assertIn("IP Russia", chains_failover.bridge_reject_reason(ch, "Proxy-62", nodes, data=data, uid="unit-7"))

        # WARP with RU IP on sub-chain is ALSO excluded while allow_ru_by=False (and geo_blocked_hops catches it on non-SP chains)
        sub_pool = [c["sid"] for c in chains_failover.bridge_pool(ch, nodes, data=data, uid="unit-4")]
        self.assertNotIn("Proxy-341", sub_pool)
        self.assertIn("Proxy-298", sub_pool)
        self.assertEqual([i for i, _w in chains_model.geo_blocked_hops(ch, nodes)], [0])

        # Turn ON per-chain allow_ru_by -> RU/BY allowed across ALL hops, bridge_pool, and parallel
        chains_model.set_allow_ru_by(data, "chain-22", True)
        self.assertTrue(chains_model.allow_ru_by(ch))
        norm = chains_model.normalize(data)
        self.assertTrue(chains_model.allow_ru_by(chains_model.find(norm, "chain-22")))

        p0_on = {c["sid"]: c["why"] for c in chains_model.pool_candidates(ch, 0, nodes=nodes, data=data)}
        p1_on = {c["sid"]: c["why"] for c in chains_model.pool_candidates(ch, 1, nodes=nodes, data=data)}
        self.assertEqual(p0_on["Proxy-62"], "")
        self.assertEqual(p1_on["Proxy-16"], "")
        self.assertEqual([c["sid"] for c in chains_failover.bridge_pool(ch, nodes, data=data, uid="unit-7")], ["Proxy-62", "Proxy-34"])
        self.assertEqual(chains_failover.bridge_reject_reason(ch, "Proxy-62", nodes, data=data, uid="unit-7"), "")
        self.assertEqual(chains_model.parallel_candidate_problem(ch, 1, "Proxy-16", nodes=nodes, front=True, enabled=True), "")

        # Turn OFF per-chain allow_ru_by -> key removed, blocked again
        chains_model.set_allow_ru_by(data, "chain-22", False)
        self.assertNotIn("allow_ru_by", ch)
        self.assertFalse(chains_model.allow_ru_by(ch))
        self.assertIn("IP Belarus", chains_model.chain_geo_problem(ch, "Proxy-16", nodes))

    def test_unit_runner_keep_reports_exact_geo_rejection_reason(self):
        ru_vless = _node("Proxy-62", 1134, proto="vless", ip="193.233.48.175", country="Russia", flag="🇷🇺")
        nl = _node("Proxy-298", 1338, proto="amneziawg", ip="89.105.214.203", country="Netherlands", flag="🇳🇱")
        nodes = [ru_vless, nl]
        chain = {
            "id": "chain-99",
            "name": "Test",
            "port": 1950,
            "hops": [_px("Proxy-62", proto="vless", auto=True, pool=["Proxy-62"], sets=["set-13"])],
            "unit": {"id": "unit-1", "port": 1951, "bridge_port": 0},
            "subs": [{"id": "unit-2", "ref": "Proxy-298", "port": 1952, "bridge_port": 0,
                      "hop": _px("Proxy-298", proto="amneziawg", auto=True, pool=["Proxy-298"])}],
        }
        data = {
            "sets": [{"id": "set-13", "name": "ru", "type": "vless", "types": ["vless"], "proxies": ["Proxy-62"]}],
            "chains": [chain],
        }

        logs: list[str] = []

        class _FakeWatcher:
            def __init__(self):
                self._fails = {}
                self._retry_at = {}
                self._pick_lock = chains_units.threading.Lock()
                self.state = {}

            def clock(self):
                return 100.0

            def log(self, msg):
                logs.append(str(msg))

            def _start_stopped(self, *a, **kw):
                pass

            def _probe_parallel(self, *a, **kw):
                pass

            def load(self):
                return data

            def port_free(self, port):
                return True

            def _resolve_chain(self, *a, **kw):
                return [], []

        runner = chains_units.Units(_FakeWatcher(), threads=False)
        run = chains_units._Run("chain-99")
        run.born = 100.0
        runner.runs["chain-99"] = run
        with mock.patch.object(runner, "_ensure_front", return_value=False), \
             mock.patch.object(runner, "_start_unit"), \
             mock.patch.object(runner, "_repair"), \
             mock.patch.object(runner, "_start_repick"), \
             mock.patch.object(runner, "_load", return_value=data), \
             mock.patch.object(runner, "_publish"):
            runner._keep(run, data, chain, nodes, {})

        err = run.health["unit-1"].error
        self.assertIn("Proxy-62", err)
        self.assertIn("IP Russia", err)
        self.assertIn("узлы из России и Беларуси запрещены", err)
        self.assertTrue(any("IP Russia" in ln for ln in logs), f"logs={logs}")


if __name__ == "__main__":
    unittest.main()
