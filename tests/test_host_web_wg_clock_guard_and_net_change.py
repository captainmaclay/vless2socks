"""Unit tests for WireGuard/AmneziaWG Clock Guard (TAI64N anti-replay) and
On-Bridge Wi-Fi (`net_changed`) recovery in chains_watcher."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "mods" / "chains") not in sys.path:
    sys.path.insert(0, str(ROOT / "mods" / "chains"))

from vless2socks import chain_awg, wg_clock_guard
import chains_watcher


WG_URL = (
    "wireguard://office.ed-it.ru:51820/?pk=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA%3D"
    "&peer_pk=BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB%3D"
    "&local_address=10.15.1.40%2F32&allowed_ips=192.168.1.0%2F24#WorkProxy"
)
AWG_URL = (
    "amneziawg://1.2.3.4:51820/?pk=CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC%3D"
    "&peer_pk=DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD%3D"
    "&local_address=10.8.0.2%2F32&jc=4&jmin=10&jmax=50#TestAWG"
)


class _FakeClock:
    def __init__(self, wall: float = 1796730000.0, mono: float = 1000.0) -> None:
        self.wall = float(wall)
        self.mono = float(mono)

    def get_wall(self) -> float:
        return self.wall

    def get_mono(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


class WgClockGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="wg_cg_test_")
        self.state_path = Path(self._tmp.name) / "wg_clock_guard.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_extract_date_from_http_head(self) -> None:
        head = (
            b"HTTP/1.1 204 No Content\r\n"
            b"Date: Tue, 08 Dec 2026 11:40:00 GMT\r\n"
            b"Content-Length: 0"
        )
        ts = wg_clock_guard.extract_date_from_http_head(head)
        self.assertIsNotNone(ts)
        self.assertAlmostEqual(ts, 1796730000.0, delta=2.0)

    def test_blocks_when_local_clock_ahead_by_quorum(self) -> None:
        clk = _FakeClock(wall=1796758800.0, mono=100.0)  # +8h ahead of 1796730000
        resync_calls: list[int] = []
        guard = wg_clock_guard.WgClockGuard(
            state_path=self.state_path,
            wall_clock=clk.get_wall,
            mono_clock=clk.get_mono,
            resync_fn=lambda: (resync_calls.append(1) or True),
            active_probe_enabled=False,
        )
        # 1 provider alone is not yet a quorum
        guard.record_http_date("www.gstatic.com", 1796730000.0)
        self.assertIsNone(guard.estimate_skew())
        self.assertTrue(guard.check_start(WG_URL, allow_active_probe=False).allowed)

        # 2nd independent provider agrees -> quorum confirms +8h ahead -> BLOCKED
        guard.record_http_date("cp.cloudflare.com", 1796730001.0)
        dec = guard.check_start(WG_URL, allow_active_probe=False)
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.reason, "clock_ahead")
        self.assertGreater(dec.skew_s or 0.0, 28000.0)
        self.assertIn("TAI64N", dec.message)
        self.assertEqual(len(resync_calls), 1)

        # Attempting to record peer start while clock is ahead must NOT poison watermark
        guard.note_peer_started(WG_URL)
        self.assertIsNone(guard.peer_rollback_until(WG_URL))

        # After NTP corrects wall clock back to real UTC and quorum confirms -> allowed
        clk.wall = 1796730010.0
        clk.mono += 10.0
        guard.record_http_date("www.gstatic.com", 1796730010.0)
        guard.record_http_date("cp.cloudflare.com", 1796730010.0)
        dec_ok = guard.check_start(WG_URL, allow_active_probe=False)
        self.assertTrue(dec_ok.allowed)
        self.assertEqual(dec_ok.reason, "")

    def test_disagreeing_providers_do_not_form_quorum(self) -> None:
        clk = _FakeClock(wall=1796730000.0, mono=100.0)
        guard = wg_clock_guard.WgClockGuard(
            state_path=self.state_path,
            wall_clock=clk.get_wall,
            mono_clock=clk.get_mono,
            resync_fn=lambda: False,
            active_probe_enabled=False,
        )
        guard.record_http_date("www.gstatic.com", 1796730000.0)     # skew 0
        guard.record_http_date("cp.cloudflare.com", 1796720000.0)   # skew +10000 (disagrees)
        self.assertIsNone(guard.estimate_skew())

    def test_live_forward_jump_holds_until_verified(self) -> None:
        clk = _FakeClock(wall=1796730000.0, mono=100.0)
        guard = wg_clock_guard.WgClockGuard(
            state_path=self.state_path,
            wall_clock=clk.get_wall,
            mono_clock=clk.get_mono,
            resync_fn=lambda: False,
            active_probe_enabled=False,
        )
        guard.record_http_date("www.gstatic.com", 1796730000.0)
        guard.record_http_date("cp.cloudflare.com", 1796730000.0)
        self.assertTrue(guard.check_start(WG_URL, allow_active_probe=False).allowed)

        # Sudden +600s forward jump in wall clock (monotonic only +1s)
        clk.wall += 600.0
        clk.mono += 1.0
        dec = guard.check_start(WG_URL, allow_active_probe=False)
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.reason, "clock_unverified")

        # Once HTTP Date confirms the new wall clock is actually real UTC -> released
        guard.record_http_date("www.gstatic.com", clk.wall)
        guard.record_http_date("cp.cloudflare.com", clk.wall)
        dec2 = guard.check_start(WG_URL, allow_active_probe=False)
        self.assertTrue(dec2.allowed)

    def test_tai64n_rollback_persisted_and_cleared_on_ok(self) -> None:
        clk = _FakeClock(wall=1796741822.0, mono=100.0)
        guard1 = wg_clock_guard.WgClockGuard(
            state_path=self.state_path,
            wall_clock=clk.get_wall,
            mono_clock=clk.get_mono,
            resync_fn=lambda: False,
            active_probe_enabled=False,
        )
        guard1.note_peer_started(WG_URL)
        self.assertTrue(self.state_path.exists())

        # Simulate restart after Windows rolled UTC backwards by ~3.3 hours
        clk2 = _FakeClock(wall=1796730000.0, mono=10.0)
        guard2 = wg_clock_guard.WgClockGuard(
            state_path=self.state_path,
            wall_clock=clk2.get_wall,
            mono_clock=clk2.get_mono,
            resync_fn=lambda: False,
            active_probe_enabled=False,
        )
        dec = guard2.check_start(WG_URL, allow_active_probe=False)
        self.assertTrue(dec.allowed)
        self.assertEqual(dec.reason, "tai64n_rollback")
        self.assertAlmostEqual(dec.blocked_until_utc or 0.0, 1796741822.0, delta=1.0)
        self.assertIn("TAI64N", dec.message)

        # If server WG was restarted and a check succeeds, note_peer_ok clears the rollback state
        guard2.note_peer_ok(WG_URL)
        dec_after = guard2.check_start(WG_URL, allow_active_probe=False)
        self.assertTrue(dec_after.allowed)
        self.assertEqual(dec_after.reason, "")

    def test_non_wg_url_always_allowed(self) -> None:
        clk = _FakeClock(wall=1796758800.0, mono=100.0)
        guard = wg_clock_guard.WgClockGuard(
            state_path=self.state_path,
            wall_clock=clk.get_wall,
            mono_clock=clk.get_mono,
            resync_fn=lambda: False,
            active_probe_enabled=False,
        )
        guard.record_http_date("www.gstatic.com", 1796730000.0)
        guard.record_http_date("cp.cloudflare.com", 1796730000.0)
        self.assertTrue(guard.check_start("vless://uuid@example.com:443#VLESS", allow_active_probe=False).allowed)


class PrivateAwgClockGuardTest(unittest.TestCase):
    def test_private_awg_launch_blocked_when_clock_ahead(self) -> None:
        with tempfile.TemporaryDirectory(prefix="awg_cg_") as td:
            clk = _FakeClock(wall=1796758800.0, mono=100.0)
            guard = wg_clock_guard.WgClockGuard(
                state_path=Path(td) / "cg.json",
                wall_clock=clk.get_wall,
                mono_clock=clk.get_mono,
                resync_fn=lambda: False,
                active_probe_enabled=False,
            )
            guard.record_http_date("www.gstatic.com", 1796730000.0)
            guard.record_http_date("cp.cloudflare.com", 1796730000.0)

            popen_called = []
            awg = chain_awg.PrivateAWG(
                Path(td) / "awg",
                "awg-1",
                exe=Path("mihomo.exe"),
                popen=lambda *a, **kw: popen_called.append(a),
            )
            with mock.patch.object(wg_clock_guard, "get_guard", return_value=guard):
                with self.assertRaises(chain_awg.PrivateAWGError) as ctx:
                    awg.launch(AWG_URL, via_port=2005, port=60555)
            self.assertIn("TAI64N", str(ctx.exception))
            self.assertEqual(popen_called, [])


class _FakeHost:
    def __init__(self, nodes: list[dict], urls: dict[str, str]) -> None:
        self._nodes = nodes
        self._urls = urls
        self.restarts: list[int] = []

    def node_list(self):
        return list(self._nodes)

    def node_conf(self, sid: str):
        if sid in self._urls:
            return {"ok": True, "url": self._urls[sid]}
        return {"ok": False}

    def node_restart(self, port: int):
        self.restarts.append(int(port))
        return {"ok": True}


class _FakeRt:
    def __init__(self, results: dict[int, tuple[bool, int | None]]) -> None:
        self.results = dict(results)

    def probe(self, port: int, timeout: float = 8.0, hosts=()):
        return self.results.get(int(port), (False, None))

    def exit_ip(self, port: int):
        return {}


def _make_watcher(tmp_dir: Path, data: dict, nodes: list[dict], urls: dict[str, str],
                  probe_results: dict[int, tuple[bool, int | None]],
                  clock_guard: wg_clock_guard.WgClockGuard) -> tuple[chains_watcher.Watcher, _FakeHost, list[str]]:
    logs: list[str] = []
    host = _FakeHost(nodes, urls)
    rt = _FakeRt(probe_results)
    now = [1000.0]

    w = chains_watcher.Watcher(
        load=lambda: data,
        save=lambda d: None,
        load_apps=lambda: None,
        host=host,
        rt=rt,
        save_state=lambda st: None,
        notify=lambda *a, **kw: None,
        clock=lambda: now[0],
        sleep=lambda s: None,
        log=lambda msg: logs.append(str(msg)),
        runtime_dir=lambda: tmp_dir,
    )
    w.clock_guard = clock_guard
    w.nodes = nodes
    w._step_data = data
    return w, host, logs


class WatcherNetChangeAndClockGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cw_nc_test_")
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _sample_data(self) -> tuple[dict, list[dict]]:
        chain_main = {
            "id": "chain-38",
            "name": "Главный узел 2",
            "port": 1889,
            "service": "system_tun",
            "system_tun_slot": 2,
            "hops": [{"kind": "proxy", "ref": "Proxy-10", "auto": True}],
        }
        chain_work = {
            "id": "chain-26",
            "name": "On-Bridge · WorkProxy",
            "port": 1910,
            "service": chains_watcher.chains_model.SERVICE_ONBRIDGE,
            "node": "Proxy-7",
            "hops": [
                {"kind": "proxy", "ref": "@main", "parallel": ["@reserve", "@reserve2"]},
                {"kind": "proxy", "ref": "Proxy-7"},
            ],
            "node_hop": 1,
        }
        nodes = [
            {"sid": "Proxy-10", "port": 1131, "proto": "vless", "running": True, "transitioning": False},
            {"sid": "Proxy-7", "port": 1030, "proto": "wireguard", "running": True, "transitioning": False},
        ]
        return {"chains": [chain_main, chain_work]}, nodes

    def test_poll_net_changed_clears_onbridge_backoffs_and_bumps_gen(self) -> None:
        data, nodes = self._sample_data()
        clk = _FakeClock()
        guard = wg_clock_guard.WgClockGuard(state_path=self.tmp_dir / "cg.json",
                                            wall_clock=clk.get_wall, mono_clock=clk.get_mono,
                                            active_probe_enabled=False)
        w, _host, logs = _make_watcher(self.tmp_dir, data, nodes, {"Proxy-7": WG_URL}, {}, guard)
        w._retry_at["chain-26"] = 9999.0
        w._fails["chain-26"] = 5
        w._node_fast_n = {"chain-26": 2}
        w._node_fast_at = {"chain-26": 990.0}
        w._carrier_bad_until = {("chain-26", "@main"): 9999.0}

        marker = self.tmp_dir / chains_watcher.NET_CHANGED_FILE
        marker.write_text("1796729153.3", encoding="utf-8")

        changed = w._poll_net_changed(data)
        self.assertTrue(changed)
        self.assertEqual(w._net_gen, 1)
        self.assertNotIn("chain-26", w._retry_at)
        self.assertNotIn("chain-26", w._fails)
        self.assertNotIn("chain-26", w._node_fast_n)
        self.assertNotIn(("chain-26", "@main"), w._carrier_bad_until)
        self.assertIn("chain-26", w._force)
        self.assertIn("chain-26", w._net_changed_pending)
        self.assertTrue(any("chain-26" in l and "net_changed" in l for l in logs))

    def test_mid_step_net_change_aborts_backoff_and_requeues(self) -> None:
        data, nodes = self._sample_data()
        clk = _FakeClock()
        guard = wg_clock_guard.WgClockGuard(state_path=self.tmp_dir / "cg.json",
                                            wall_clock=clk.get_wall, mono_clock=clk.get_mono,
                                            active_probe_enabled=False)
        w, host, _logs = _make_watcher(
            self.tmp_dir, data, nodes, {"Proxy-7": WG_URL},
            {1910: (False, None), 62144: (True, 50), 62145: (False, None)},
            guard,
        )
        w.probe_ports["chain-26"] = [62144, 62145]
        w._net_gen = 1

        orig_probe = w._probe
        def _probe_with_net_switch(port: int, timeout=chains_watcher.PROBE_S, hosts=()):
            res = orig_probe(port, timeout, hosts)
            if int(port) == 62145:
                w._net_gen = 2  # Wi-Fi switched mid-check!
            return res
        w._probe = _probe_with_net_switch

        w._check("chain-26", data["chains"][1], via=1889, restarted=False)

        self.assertEqual(host.restarts, [])  # did not waste NODE_RESTART on stale network
        self.assertNotIn("chain-26", w._retry_at)  # no backoff on stale failure
        self.assertIn("chain-26", w._force)  # queued for immediate clean check

    def test_carrier_up_wakes_dependent_onbridge(self) -> None:
        data, nodes = self._sample_data()
        clk = _FakeClock()
        guard = wg_clock_guard.WgClockGuard(state_path=self.tmp_dir / "cg.json",
                                            wall_clock=clk.get_wall, mono_clock=clk.get_mono,
                                            active_probe_enabled=False)
        w, _host, logs = _make_watcher(
            self.tmp_dir, data, nodes, {"Proxy-7": WG_URL},
            {1889: (True, 120)},
            guard,
        )
        w.chain_state["chain-38"] = {"ok": False}
        w.chain_state["chain-26"] = {"ok": False}
        w._retry_at["chain-26"] = 9999.0
        w._fails["chain-26"] = 4
        w._node_fast_n = {"chain-26": 2}

        w._check("chain-38", data["chains"][0], via=1131, restarted=True)

        self.assertNotIn("chain-26", w._retry_at)
        self.assertNotIn("chain-26", w._node_fast_n)
        self.assertIn("chain-26", w._force)
        self.assertTrue(any("waking dependent On-Bridge chains: chain-26" in l for l in logs))

    def test_tai64n_rollback_suppresses_restart_spam_and_sets_diagnosis(self) -> None:
        data, nodes = self._sample_data()
        # Persist a future watermark (+3.3h), then roll clock back
        clk = _FakeClock(wall=1796741822.0, mono=100.0)
        guard = wg_clock_guard.WgClockGuard(state_path=self.tmp_dir / "cg.json",
                                            wall_clock=clk.get_wall, mono_clock=clk.get_mono,
                                            active_probe_enabled=False)
        guard.note_peer_started(WG_URL)
        clk.wall = 1796730000.0
        clk.mono += 10.0

        w, host, _logs = _make_watcher(
            self.tmp_dir, data, nodes, {"Proxy-7": WG_URL},
            {1910: (False, None), 62144: (True, 50), 62145: (False, None)},
            guard,
        )
        w.probe_ports["chain-26"] = [62144, 62145]

        w._check("chain-26", data["chains"][1], via=1889, restarted=False)

        self.assertEqual(host.restarts, [])  # NO useless NODE_RESTART spam
        st = w.chain_state["chain-26"]
        self.assertFalse(st["ok"])
        self.assertIn("TAI64N", st["error"])
        # Gentle 120s retry delay instead of 15s thrashing
        self.assertAlmostEqual(w._retry_at["chain-26"] - 1000.0, 120.0, delta=1.0)

    def test_restart_exit_node_blocked_when_clock_ahead(self) -> None:
        data, nodes = self._sample_data()
        clk = _FakeClock(wall=1796758800.0, mono=100.0)
        guard = wg_clock_guard.WgClockGuard(state_path=self.tmp_dir / "cg.json",
                                            wall_clock=clk.get_wall, mono_clock=clk.get_mono,
                                            active_probe_enabled=False)
        guard.record_http_date("www.gstatic.com", 1796730000.0)
        guard.record_http_date("cp.cloudflare.com", 1796730000.0)

        w, host, logs = _make_watcher(self.tmp_dir, data, nodes, {"Proxy-7": WG_URL}, {}, guard)
        res = w._restart_exit_node("Proxy-7", 1030, why="test", cid="chain-26")

        self.assertFalse(res)
        self.assertEqual(host.restarts, [])
        self.assertTrue(any("blocked by Clock Guard (clock_ahead)" in l for l in logs))


if __name__ == "__main__":
    unittest.main()
