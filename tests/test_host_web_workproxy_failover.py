"""WorkProxy / bridgeless On-Bridge failover and SelfRecovery tests (27.11.2026):
1. gui.py: live-process SelfRecovery must not restart a node riding a chain (`chain_bridge`); split-tunnel WireGuard
   nodes (e.g. WorkProxy) use `chain_runtime.probe_split` instead of `probe_socks5_tunnel` (which leaves via fallback).
2. chains_watcher.py:
   - Immediate NODE_RESTART on "выход не отвечает" while bridge1 is alive (no 30 s backoff, no chain xray stop),
     with cooldown / max-attempts guard and CARRIER_RETRY_CAP_S cap on bridgeless chains.
   - Immediate NODE_RESTART of a WireGuard / AmneziaWG exit node when hop 1 switches its active carrier/member
     and the UDP tunnel broke (skipped if the tunnel survived).
   - Memory-only carrier failover on bridgeless On-Bridge when probe-1 fails on half-dead @main while @reserve /
     @reserve2 passes full probes, plus automatic return after CARRIER_RETURN_S of healthy primary probes.
4. chains_watcher.py / chains_units.py: stale `units` / `active` keys are dropped from chain_state when a chain
   runs without a front or when units.stop() finishes.

Pure fakes / temp dirs only: no Tk, no live vless2socks IPC, no real xray process."""

from __future__ import annotations

import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MODS_CHAINS = ROOT / "mods" / "chains"
for p in (ROOT, MODS_CHAINS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import chains_model
import chains_watcher as cw
import gui


WORKPROXY_WG_URL = (
    "wireguard://office.ed-it.ru:51820/?pk=OPV0p1kEkKyeOTkCC51WWh4P9TQUizDUYDDmjuudLlE%3D"
    "&peer_pk=jPaO2NOxkthWqCll7nF%2B7wwOyNT0AxKUVfg8SBb93zQ%3D"
    "&local_address=10.15.1.40%2F32"
    "&allowed_ips=192.168.1.0%2F24%2C10.100.20.9%2F32&keepalive=20&dns=8.8.8.8#WorkProxy"
)
FULL_WG_URL = (
    "wireguard://vpn.example.com:51820/?pk=OPV0p1kEkKyeOTkCC51WWh4P9TQUizDUYDDmjuudLlE%3D"
    "&peer_pk=jPaO2NOxkthWqCll7nF%2B7wwOyNT0AxKUVfg8SBb93zQ%3D"
    "&local_address=10.8.0.2%2F32&allowed_ips=0.0.0.0%2F0#FullWG"
)


class _DummyApp:
    def __getattr__(self, _name):
        return lambda *a, **k: None


def _fake_proxy(**kw):
    p = object.__new__(gui.ProxyInstance)
    d = dict(
        cfg={
            "sid": "Proxy-7",
            "name": "WorkProxy",
            "url": WORKPROXY_WG_URL,
            "listen": "127.0.0.1:1030",
            "chain_bridge": {"chain": "chain-26", "port": 2005},
        },
        app=_DummyApp(),
        running=True,
        healthy=True,
        is_transitioning=False,
        process=types.SimpleNamespace(poll=lambda: None),
        frame=None,
        geo_card_label=None,
        geo_info={"verified": True, "ip": "1.2.3.4"},
        _start_time=0.0,
        _consecutive_unhealthy=0,
        _upstream_failures=0,
        _recovery_restart_count=0,
        _in_recovery_restart=False,
        _last_recovery_restart=0.0,
        _manual_stop=False,
        _last_tunnel_probe=0.0,
        _port_ok_at=-1e9,
        _ip_confirmed_at=0.0,
        _bridge_ip_confirmed=None,
    )
    d.update(kw)
    p.__dict__.update(d)
    p._set_state = lambda *a: None
    p._log = lambda *a: None
    p._dispatch_ui = lambda fn: None
    p.is_auto_reconnect_enabled = lambda: True
    p._backoff_blocked = lambda: False
    p.is_bridge_node = lambda: False
    p._bridge_route_active = lambda: False
    return p


class GuiSelfRecoveryAndSplitProbeTest(unittest.TestCase):
    def test_self_recovery_disabled_when_riding_chain(self):
        self.assertFalse(gui.self_recovery_allowed(True))
        self.assertTrue(gui.self_recovery_allowed(False))

        p = _fake_proxy()
        restarts = []
        p.restart = lambda blocking=True: restarts.append(blocking)
        with mock.patch.object(gui.time, "time", return_value=1000.0):
            for _ in range(gui.SELF_RECOVERY_FAIL_THRESHOLD + 2):
                gui.ProxyInstance.apply_health_status(p, False)
        self.assertFalse(p.healthy, "UI still reports unhealthy state")
        self.assertEqual(restarts, [], "GUI SelfRecovery must not restart a live chain_bridge node")

        # Without chain_bridge, SelfRecovery behaves as before
        p.cfg.pop("chain_bridge", None)
        p._consecutive_unhealthy = 0
        with mock.patch.object(gui.time, "time", return_value=1000.0):
            for _ in range(gui.SELF_RECOVERY_FAIL_THRESHOLD):
                gui.ProxyInstance.apply_health_status(p, False)
        self.assertEqual(len(restarts), 1, "ordinary node without chain_bridge still self-recovers")

    def test_idle_tun_nodes_throttle_probes_and_suppress_self_recovery(self):
        self.assertGreaterEqual(gui.TUN_IDLE_PROBE_INTERVAL_S, 120.0)
        p = _fake_proxy(
            cfg={"sid": "Proxy-999", "name": "IdleVLESS", "url": "vless://u@198.51.100.10:443#idle",
                 "listen": "127.0.0.1:1299"},
            _system_tun_mode="tunnel",
            _last_tunnel_probe=1000.0,
        )
        p.is_bridge_node = lambda: True   # even an unpinned bridge-group node is throttled when idle in TUN
        p.is_system_proxy = lambda: False
        p.is_work_proxy = lambda: False
        p.is_telegram_proxy = lambda: False
        p._bridge_via_active = lambda: False
        p.has_onbridge_chain = lambda: False

        probes = []
        restarts = []
        p.restart = lambda blocking=True: restarts.append(blocking)

        with mock.patch.object(gui, "_active_chain_sids", return_value=frozenset({"Proxy-1"})), \
             mock.patch.object(gui, "is_port_alive", return_value=True), \
             mock.patch.object(gui, "probe_socks5_tunnel", side_effect=lambda h, pt, timeout=2.5, deep=False: (
                 probes.append((pt, deep)) or (True, ""))):
            # At +30 s (< TUN_IDLE_PROBE_INTERVAL_S): no hairpin probe runs!
            with mock.patch.object(gui.time, "time", return_value=1030.0):
                self.assertTrue(gui.ProxyInstance.check_health_sync(p))
            self.assertEqual(probes, [])

            # At +185 s (>= TUN_IDLE_PROBE_INTERVAL_S): lightweight shallow probe runs once
            with mock.patch.object(gui.time, "time", return_value=1185.0):
                self.assertTrue(gui.ProxyInstance.check_health_sync(p))
            self.assertEqual(probes, [(1299, False)])

            # Consecutive unhealthy sweeps do NOT trigger SelfRecovery thrashing on idle TUN node
            with mock.patch.object(gui.time, "time", return_value=1200.0):
                for _ in range(gui.SELF_RECOVERY_FAIL_THRESHOLD + 2):
                    gui.ProxyInstance.apply_health_status(p, False)
            self.assertFalse(p.healthy)
            self.assertEqual(restarts, [])

            # Active/direct node (_system_tun_mode="direct") still probes every 20 s and self-recovers normally
            p._system_tun_mode = "direct"
            p._last_tunnel_probe = 1200.0
            p._consecutive_unhealthy = 0
            probes.clear()
            with mock.patch.object(gui.time, "time", return_value=1225.0):
                self.assertTrue(gui.ProxyInstance.check_health_sync(p))
            self.assertEqual(probes, [(1299, True)])
            with mock.patch.object(gui.time, "time", return_value=1230.0):
                for _ in range(gui.SELF_RECOVERY_FAIL_THRESHOLD):
                    gui.ProxyInstance.apply_health_status(p, False)
            self.assertEqual(len(restarts), 1)

    def test_probe_split_tunnel_helper(self):
        from vless2socks import chain_runtime

        self.assertIsNone(gui._probe_split_tunnel("vless://u@192.0.2.1:443", 1081))
        self.assertIsNone(gui._probe_split_tunnel(FULL_WG_URL, 1082))

        with mock.patch.object(chain_runtime, "node_split_targets", return_value=[]), \
             mock.patch.object(chain_runtime, "probe_split", return_value=(True, 120)) as ps:
            res = gui._probe_split_tunnel(WORKPROXY_WG_URL, 1030, timeout=6.0)
        self.assertEqual(res, (True, ""))
        ps.assert_called_once()
        # Rule (04.12.2026): split-tunnel WG probes ONLY the pinned hosts, never arbitrary AllowedIPs.
        self.assertEqual(ps.call_args[0][1], ["192.168.1.138", "192.168.1.110:8080"])
        self.assertNotIn("10.100.20.9", ps.call_args[0][1])

        with mock.patch.object(chain_runtime, "node_split_targets", return_value=["192.168.1.138"]), \
             mock.patch.object(chain_runtime, "probe_split", return_value=(False, None)):
            res2 = gui._probe_split_tunnel(WORKPROXY_WG_URL, 1030, timeout=6.0)
        self.assertFalse(res2[0])

    def test_split_tunnel_never_scans_allowed_ips_or_port_22(self):
        import socket
        import struct
        import threading
        from vless2socks import chain_runtime

        self.assertEqual(chain_runtime.SPLIT_DEFAULT_HOSTS, ("192.168.1.138", "192.168.1.110:8080"))
        self.assertEqual(chain_runtime.SPLIT_PORTS, (80,))
        self.assertIn(22, chain_runtime.SPLIT_FORBIDDEN_PORTS)

        routes = ["192.168.1.0/24", "192.168.1.220/32", "10.100.20.9/32", "172.31.0.0/16"]
        self.assertEqual(chain_runtime.split_targets(routes), ["192.168.1.138", "192.168.1.110:8080"])
        # Fail closed if the tunnel's AllowedIPs do not route the pinned host
        self.assertEqual(chain_runtime.split_targets(["10.20.0.0/16", "10.20.30.40/32"]), [])
        # Port 22 is rejected even if passed explicitly
        self.assertEqual(chain_runtime.split_targets(routes, allowed_targets=["192.168.1.138:22"]), [])

        # Live fake SOCKS5: probe_split dials ONLY (192.168.1.138, 80), never port 22 or 192.168.1.220,
        # and sends HTTP/1.1 GET with Host (mock drops HEAD with empty EOF, reproducing 192.168.1.138:80 nginx).
        self.assertTrue(chain_runtime.SPLIT_HELLO.startswith(b"GET /"))
        self.assertEqual(
            chain_runtime._split_hello("192.168.1.138", 80),
            b"GET / HTTP/1.1\r\nHost: 192.168.1.138\r\nConnection: close\r\n\r\n",
        )
        self.assertEqual(
            chain_runtime._split_hello("192.168.1.110", 8080),
            b"GET / HTTP/1.1\r\nHost: 192.168.1.110:8080\r\nConnection: close\r\n\r\n",
        )
        seen: list[tuple[str, int]] = []
        received: list[bytes] = []
        drop_hosts: set[tuple[str, int]] = set()
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(16)
        srv_port = srv.getsockname()[1]

        def serve():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                with c:
                    try:
                        c.recv(3)
                        c.sendall(b"\x05\x00")
                        h = c.recv(4)
                        ip = socket.inet_ntoa(c.recv(4)) if h[3] == 1 else c.recv(c.recv(1)[0]).decode()
                        p = struct.unpack("!H", c.recv(2))[0]
                        seen.append((ip, p))
                        c.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                        req = c.recv(4096)
                        received.append(req)
                        if (ip, p) in drop_hosts:
                            continue
                        expected_host = f"Host: {ip}\r\n".encode() if p == 80 else f"Host: {ip}:{p}\r\n".encode()
                        # Mimic nginx/1.22.1 on 192.168.1.138:80: drop HEAD with empty EOF, answer GET + Host
                        if req.startswith(b"GET / HTTP/1.1\r\n") and (b"\r\n" + expected_host) in req:
                            c.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                    except OSError:
                        pass

        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(srv.close)
        self.addCleanup(chain_runtime._split_good.clear)

        ok, ms = chain_runtime.probe_split(
            srv_port, ["192.168.1.138", "192.168.1.138:22", ("192.168.1.220", 22)],
            timeout=2.0, node_port=41030,
        )
        self.assertTrue(ok)
        self.assertGreaterEqual(ms, 1)
        self.assertEqual(seen, [("192.168.1.138", 80)])
        self.assertEqual(len(received), 1)
        self.assertTrue(received[0].startswith(b"GET / HTTP/1.1\r\nHost: 192.168.1.138\r\n"))
        self.assertIn(b"\r\nConnection: close\r\n\r\n", received[0])
        self.assertEqual(chain_runtime._split_good[41030], ("192.168.1.138", 80))

        # Failover: when 192.168.1.138:80 is down, probe_split falls back to 192.168.1.110:8080
        seen.clear()
        received.clear()
        drop_hosts.add(("192.168.1.138", 80))
        ok2, ms2 = chain_runtime.probe_split(
            srv_port, list(chain_runtime.SPLIT_DEFAULT_HOSTS),
            timeout=2.0, node_port=41030,
        )
        self.assertTrue(ok2)
        self.assertGreaterEqual(ms2, 1)
        self.assertEqual(seen, [("192.168.1.138", 80), ("192.168.1.110", 8080)])
        self.assertTrue(received[-1].startswith(b"GET / HTTP/1.1\r\nHost: 192.168.1.110:8080\r\n"))
        self.assertEqual(chain_runtime._split_good[41030], ("192.168.1.110", 8080))

    def test_check_health_sync_uses_split_probe_for_workproxy(self):
        p = _fake_proxy(_start_time=100.0, _last_tunnel_probe=0.0)
        p.is_telegram_proxy = lambda: False
        p._is_amneziawg = lambda: False
        with mock.patch.object(gui, "is_port_alive", return_value=True), \
             mock.patch.object(gui, "_probe_split_tunnel", return_value=(True, "")) as sp, \
             mock.patch.object(gui, "probe_socks5_tunnel", side_effect=AssertionError("must not call HTTP probe")), \
             mock.patch.object(gui.time, "time", return_value=200.0):
            ok = gui.ProxyInstance.check_health_sync(p)
        self.assertTrue(ok)
        sp.assert_called_once()


class _FakeHost:
    def __init__(self, nodes):
        self.nodes = list(nodes)
        self.restarts: list[int] = []

    def node_list(self):
        return list(self.nodes)

    def node_restart(self, port: int):
        self.restarts.append(int(port))
        return {"ok": True}

    def node_start(self, _port: int):
        return {"ok": True}

    def node_conf(self, sid: str):
        if sid == "Proxy-7":
            return {"ok": True, "url": WORKPROXY_WG_URL}
        return {"ok": False}

    def node_chain_bridge(self, _sid: str, _cid: str, _port: int):
        return {"ok": True}

    def clear_chain_bridge(self, _sid: str):
        return {"ok": True}


class _FakeRt:
    def __init__(self, probe_fn):
        self._probe_fn = probe_fn
        self._next_port = 55000

    def probe(self, port: int, timeout: float = 8.0, hosts=()):
        return self._probe_fn(int(port), timeout)

    def free_port(self):
        self._next_port += 1
        return self._next_port

    def exit_ip(self, _port: int):
        return {}


def _workproxy_data():
    return {
        "version": 1,
        "counter": 38,
        "chains": [
            {
                "id": "chain-38",
                "name": "Главный узел 2",
                "auto": True,
                "port": 1889,
                "hops": [{"kind": "proxy", "ref": "Proxy-368", "auto": True, "pool": ["Proxy-368"]}],
                "service": "system_tun_2",
            },
            {
                "id": "chain-30",
                "name": "Резервный узел",
                "auto": True,
                "port": 1914,
                "hops": [{"kind": "proxy", "ref": "Proxy-350", "auto": True, "pool": ["Proxy-350"]}],
                "reserve_node": True,
            },
            {
                "id": "chain-35",
                "name": "Резервный узел 2",
                "auto": True,
                "port": 1906,
                "hops": [{"kind": "proxy", "ref": "Proxy-351", "auto": True, "pool": ["Proxy-351"]}],
                "reserve_node": 2,
            },
            {
                "id": "chain-26",
                "name": "On-Bridge · WorkProxy",
                "auto": True,
                "port": 1910,
                "hops": [
                    {"kind": "proxy", "ref": "@main", "parallel": ["@reserve", "@reserve2"], "auto": False, "pool": []},
                    {"kind": "proxy", "ref": "Proxy-7"},
                ],
                "exit_node": True,
                "node_hop": 1,
                "bridge_port": 2005,
                "service": "on_bridge",
                "node": "Proxy-7",
                "parallel_main": False,
            },
        ],
    }


def _workproxy_nodes():
    return [
        {
            "sid": "Proxy-7",
            "name": "WorkProxy",
            "listen": "127.0.0.1:1030",
            "port": 1030,
            "proto": "wireguard",
            "running": True,
            "transitioning": False,
            "chain_bridge": {"chain": "chain-26", "port": 2005},
        },
    ]


class ChainsWatcherWorkProxyFailoverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_wp_fo_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.now = [1000.0]
        self.logs: list[str] = []
        self.data = _workproxy_data()
        self.nodes = _workproxy_nodes()
        self.host = _FakeHost(self.nodes)

    def _make_watcher(self, probe_fn):
        rt = _FakeRt(probe_fn)
        w = cw.Watcher(
            host=self.host,
            load=lambda: self.data,
            save=lambda d: d,
            load_apps=lambda: {"instances": []},
            save_state=lambda _d: None,
            load_state=lambda: {},
            runtime_dir=lambda: self.tmp,
            rt=rt,
            clock=lambda: self.now[0],
            sleep=lambda _s: None,
            log=self.logs.append,
            units={"threads": False},
            on_demand_file=self.tmp / "on_demand.json",
            parallel=False,
        )
        w.nodes = self.nodes
        w._step_data = self.data
        w.reserve_rcs = {
            1: chains_model.find(self.data, "chain-30"),
            2: chains_model.find(self.data, "chain-35"),
        }
        w.reserve_rc = w.reserve_rcs[1]
        return w

    def test_fast_node_restart_on_exit_unresponsive_recovers_without_backoff(self):
        # First probe of chain-26 (:1910) fails, probe-1 (60001) succeeds, probe-2 (60002) fails;
        # after immediate NODE_RESTART Proxy-7 :1030, re-probe of :1910 succeeds.
        def probe_fn(port, _timeout):
            if port == 60001:
                return True, 120
            if port == 60002:
                return False, None
            if port == 1910:
                return (True, 450) if self.host.restarts else (False, None)
            return False, None

        w = self._make_watcher(probe_fn)
        chain = chains_model.find(self.data, "chain-26")
        w.probe_ports["chain-26"] = [60001, 60002]
        w.sigs["chain-26"] = "keep-sig"

        w._check("chain-26", chain, via=1889, restarted=False)

        self.assertEqual(self.host.restarts, [1030], "immediate NODE_RESTART on exit node")
        st = w.state_of("chain-26")
        self.assertTrue(st.get("ok"), f"chain recovered immediately: {st}")
        self.assertEqual(st.get("error"), "")
        self.assertNotIn("chain-26", w._retry_at, "no 30 s backoff scheduled")
        self.assertEqual(w.sigs.get("chain-26"), "keep-sig", "chain xray was not scheduled for teardown")

    def test_fast_node_restart_respects_max_and_caps_carrier_backoff(self):
        # Exit stays dead even after fast restart -> fast restart capped at NODE_FAST_RESTART_MAX,
        # and bridgeless backoff is capped at CARRIER_RETRY_CAP_S (15 s), not 30/60/120/300 s.
        def probe_fn(port, _timeout):
            return (True, 100) if port == 60001 else (False, None)

        w = self._make_watcher(probe_fn)
        chain = chains_model.find(self.data, "chain-26")
        w.probe_ports["chain-26"] = [60001, 60002]

        for _ in range(cw.NODE_FAST_RESTART_MAX + 2):
            self.now[0] += cw.NODE_FAST_RESTART_COOLDOWN_S + 5.0
            w._check("chain-26", chain, via=1889, restarted=False)
            delay = w._retry_at["chain-26"] - self.now[0]
            self.assertLessEqual(delay, cw.CARRIER_RETRY_CAP_S, "bridgeless retry capped at CARRIER_RETRY_CAP_S")

        self.assertEqual(len(self.host.restarts), cw.NODE_FAST_RESTART_MAX)

    def test_udp_exit_restarted_on_hop1_carrier_switch_only_if_broken(self):
        broken = [False]

        def probe_fn(port, _timeout):
            if port == 61000:  # @main
                return (False, None) if broken[0] else (True, 120)
            if port == 61001:  # @reserve
                return True, 150
            if port == 1910:
                if broken[0] and not self.host.restarts:
                    return False, None
                return True, 400
            return False, None

        w = self._make_watcher(probe_fn)
        w.par_ports["chain-26"] = {0: [("@main", 61000), ("@reserve", 61001)]}

        # Initial observation: @main active
        w._probe_parallel("chain-26")
        self.assertEqual(self.host.restarts, [])

        # @main dies -> active moves @main -> @reserve; exit probe fails -> immediate NODE_RESTART
        broken[0] = True
        w._probe_parallel("chain-26")
        self.assertEqual(self.host.restarts, [1030])
        self.assertTrue(w.state_of("chain-26").get("ok"))

        # Now @main comes back -> active moves @reserve -> @main; exit probe succeeds -> NO restart
        self.now[0] += cw.NODE_FAST_RESTART_COOLDOWN_S + 5.0
        broken[0] = False
        w._probe_parallel("chain-26")
        self.assertEqual(self.host.restarts, [1030], "tunnel survived switch: no redundant restart")

    def test_carrier_failover_and_return_on_half_dead_main(self):
        # probe-1 fails (half-dead @main), @reserve (:1914) passes full probe -> memory-only override to @reserve
        def probe_fn(port, _timeout):
            if port in (1910, 60001, 60002):
                return False, None
            if port == 1914:
                return True, 160
            return False, None

        w = self._make_watcher(probe_fn)
        chain = chains_model.find(self.data, "chain-26")
        w.probe_ports["chain-26"] = [60001, 60002]

        with mock.patch.object(chains_model, "system_tun_on", return_value=True), \
             mock.patch.object(chains_model, "chains_main_port", return_value=1889), \
             mock.patch.object(chains_model, "chains_main_chain", return_value=chains_model.find(self.data, "chain-38")), \
             mock.patch.object(chains_model, "reserve_settings", return_value={"enabled": True}):
            w._check("chain-26", chain, via=1889, restarted=False)
            self.assertEqual(w._carrier_override.get("chain-26"), "@reserve")
            self.assertIn("chain-26", w._force, "immediate restart scheduled without backoff")
            self.assertNotIn("chain-26", w._retry_at)

            via, err = w._resolve_carrier_via(self.data, chain)
            self.assertEqual((via, err), (1914, ""), "override resolves via @reserve :1914")

            par = w.parallel_members(chain, self.nodes, {"instances": []}, ni=1)
            par_sids = [sid for sid, _u in par.get(0, [])]
            self.assertNotIn("@reserve", par_sids, "active override carrier is not duplicated in parallel members")
            self.assertIn("@main", par_sids, "original primary @main stays monitored in parallel members")
            self.assertIn("@reserve2", par_sids)

            # While @main stays healthy < CARRIER_RETURN_S, override remains
            w._force.clear()
            w._check_carrier_return("chain-26", [{"sid": "@reserve", "ok": True}, {"sid": "@main", "ok": True}])
            self.assertEqual(w._carrier_override.get("chain-26"), "@reserve")

            # After CARRIER_RETURN_S of healthy @main, override clears and immediate return is scheduled
            self.now[0] += cw.CARRIER_RETURN_S + 1.0
            w._check_carrier_return("chain-26", [{"sid": "@reserve", "ok": True}, {"sid": "@main", "ok": True}])
            self.assertNotIn("chain-26", w._carrier_override)
            self.assertIn("chain-26", w._force)

    def test_carrier_failover_after_fast_node_restart_exhausted_and_hold(self):
        # @main answers HTTP probe-1 (60001), so bad == ni_cur == 1 ("выход не отвечает").
        # Once NODE_FAST_RESTART_MAX fast restarts fail to restore chain-26 (:1910), Watcher fails over
        # from @main (:1889) to live @reserve (:1914) and holds there for BAD_BRIDGE_S without ping-pong.
        def probe_fn(port, _timeout):
            if port == 60001:
                return True, 90
            if port in (1910, 60002):
                return False, None
            if port == 1914:
                return True, 140
            return False, None

        w = self._make_watcher(probe_fn)
        chain = chains_model.find(self.data, "chain-26")
        w.probe_ports["chain-26"] = [60001, 60002]

        with mock.patch.object(chains_model, "system_tun_on", return_value=True), \
             mock.patch.object(chains_model, "chains_main_port", return_value=1889), \
             mock.patch.object(chains_model, "chains_main_chain", return_value=chains_model.find(self.data, "chain-38")), \
             mock.patch.object(chains_model, "reserve_settings", return_value={"enabled": True}):
            # Fast restart #1: tries exit restart first, no carrier switch yet
            w._check("chain-26", chain, via=1889, restarted=False)
            self.assertEqual(len(self.host.restarts), 1)
            self.assertNotIn("chain-26", getattr(w, "_carrier_override", {}))

            # Fast restart #2 (== NODE_FAST_RESTART_MAX) still fails -> immediately fails over to @reserve!
            self.now[0] += cw.NODE_FAST_RESTART_COOLDOWN_S + 5.0
            w._check("chain-26", chain, via=1889, restarted=False)
            self.assertEqual(len(self.host.restarts), cw.NODE_FAST_RESTART_MAX)
            self.assertEqual(w._carrier_override.get("chain-26"), "@reserve")
            self.assertIn("chain-26", w._force)
            self.assertNotIn("chain-26", w._retry_at)
            self.assertIn("переключение на @reserve", w.state_of("chain-26").get("error", ""))

            # Even though @main answers HTTP in par[0], _check_carrier_return holds during BAD_BRIDGE_S (no ping-pong)
            w._force.clear()
            self.now[0] += cw.CARRIER_RETURN_S + 10.0
            w._check_carrier_return("chain-26", [{"sid": "@reserve", "ok": True}, {"sid": "@main", "ok": True}])
            self.assertEqual(w._carrier_override.get("chain-26"), "@reserve")
            self.assertNotIn("chain-26", w._force)

            # Once BAD_BRIDGE_S + CARRIER_RETURN_S elapse with healthy @main, return is allowed again
            self.now[0] += cw.BAD_BRIDGE_S
            w._check_carrier_return("chain-26", [{"sid": "@reserve", "ok": True}, {"sid": "@main", "ok": True}])
            self.now[0] += cw.CARRIER_RETURN_S + 1.0
            w._check_carrier_return("chain-26", [{"sid": "@reserve", "ok": True}, {"sid": "@main", "ok": True}])
            self.assertNotIn("chain-26", w._carrier_override)
            self.assertIn("chain-26", w._force)

    def test_resolve_carrier_via_falls_back_when_primary_disabled(self):
        w = self._make_watcher(lambda _p, _t: (True, 100))
        chain = chains_model.find(self.data, "chain-26")
        with mock.patch.object(chains_model, "system_tun_on", return_value=False), \
             mock.patch.object(chains_model, "reserve_settings", return_value={"enabled": True}):
            via, err = w._resolve_carrier_via(self.data, chain)
        self.assertEqual((via, err), (1914, ""))
        self.assertEqual(w._carrier_override.get("chain-26"), "@reserve")

    def test_stale_units_cleared_on_plain_chain_and_units_stop(self):
        w = self._make_watcher(lambda _p, _t: (True, 100))
        w.chain_state["chain-26"] = {
            "ok": True,
            "via": 1889,
            "units": [{"id": "unit-2", "ref": "Proxy-121", "active": True}],
            "active": "unit-2",
        }
        w._clear_units_state("chain-26")
        st = w.state_of("chain-26")
        self.assertNotIn("units", st)
        self.assertNotIn("active", st)
        self.assertTrue(st.get("ok"))


if __name__ == "__main__":
    unittest.main()
