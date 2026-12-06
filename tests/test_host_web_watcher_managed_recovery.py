"""Unit tests for Watcher managed-mode VLESS recovery, hop-0 parallel port filtering
for PrivateAWG / UdpBridgeMux, and UdpBridgeMux exponential blackhole backoff.

Covers:
1. `_shared_vless_converge` in managed `triple_vless_awg` mode:
   - Healthy managed chain preserves diversity (never converges onto peer VLESS).
   - Failing / down / error / broken-hop1 managed `triple_vless_awg` chain rescues onto
     a proven working VLESS donor (from Reserve signal or e2e-ready peer).
   - Non-VLESS managed modes (`triple_awg_awg`) remain skipped.
2. `_repick_hop1` in managed `triple_vless_awg` mode:
   - Prefers distinct healthy VLESS candidates over peer-used VLESS (preserves diversity).
   - Falls back to proven working peer VLESS (`_preferred_vless_sids`) when no distinct
     healthy candidate is available, rather than starving a dead chain.
   - Last-resort rescue retries a proven working preferred VLESS even if previously marked bad.
3. `_build_hop0_via_ports` / `_start_privates` wiring:
   - Keeps primary port first when running/valid.
   - Filters out stopped, transitioning, missing, watcher-held, failed, bad-marked, and
     previously-dead parallel hop-0 entries so `UdpBridgeMux` never gets unready ports.
4. `UdpBridgeMux` blackhole backoff:
   - Fast first failover at `blackhole_timeout_s` (default 2.5s) when backup is healthy.
   - Exponential backoff (`base * 2**cycle`, capped at `blackhole_max_timeout_s`) after
     a full cycle across all upstreams yields zero RX packets.
   - Immediate reset on any valid RX packet, `reset_blackhole_backoff()`, and `update_upstreams()`.
"""

from __future__ import annotations

import json
import select
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Optional
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import test_chains_mod as tcm  # noqa: E402
from tests import test_chains_watcher_main_modes as tmm  # noqa: E402

import chains_model  # noqa: E402
import chains_watcher  # noqa: E402
from vless2socks.udp_bridge_mux import (  # noqa: E402
    DEFAULT_BLACKHOLE_MAX_TIMEOUT_S,
    DEFAULT_BLACKHOLE_TIMEOUT_S,
    UdpBridgeMux,
)

_PARALLEL0 = chains_watcher.PARALLEL


def setUpModule() -> None:
    chains_watcher.PARALLEL = False


def tearDownModule() -> None:
    chains_watcher.PARALLEL = _PARALLEL0


def _awg_url(host: str, port: int = 51830, key: str = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=") -> str:
    return tmm._awg_url(host, port=port, key=key)


class _ViaPortsFakeAWG(tmm.FakeAWG):
    """FakeAWG variant that records `via_ports` passed by `_start_privates`."""

    def __init__(self, log: list, chain_dir: Path, name: str):
        super().__init__(log, chain_dir, name)
        self.via_ports: Optional[list[int]] = None

    def launch(self, url, via_port, port=0, *, via_ports=None, on_switch=None):
        self.via_ports = list(via_ports) if via_ports is not None else None
        return super().launch(url, via_port, port)


class _ManagedWatcherBase(tmm.Base):
    def _make_managed_pair(self):
        nodes = [
            tcm.node(f"VLESS-{i}", 1400 + i, f"vless-{i}", proto="vless", running=True)
            for i in range(1, 7)
        ] + [
            tcm.node(f"AWG-Exit-{i}", 1600 + i, f"awg-exit-{i}", proto="amneziawg", running=False)
            for i in range(1, 4)
        ]
        urls = {
            f"AWG-Exit-{i}": _awg_url(f"198.51.100.{30 + i}", 51820 + i, key=f"{chr(64 + i) * 43}=")
            for i in range(1, 4)
        }
        d = chains_model.empty()
        with mock.patch.object(chains_model, "system_tun_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "system_tun_mode_sets", return_value=([], [])), \
             mock.patch.object(chains_model, "reserve_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "reserve_mode_sets", return_value=([], [])), \
             mock.patch.object(chains_model, "reserve_settings",
                               side_effect=lambda slot=1, get=None: {"enabled": True, "stored": True, "default_all": False}):
            c_main, _ = chains_model.ensure_system_tun_chain(d, nodes, port=1888, enabled=True, create=True, slot=1)
            c_rsv1, _ = chains_model.ensure_reserve_chain(d, nodes, enabled=True, create=True, slot=1)
        assert c_main is not None and c_rsv1 is not None
        d = chains_model.normalize(d)
        w = self.make(d, nodes=nodes, urls=urls)
        w.nodes = list(nodes)
        w._step_data = self.data
        self.rt.par_ports_alive.update({1401, 1402, 1403, 1404, 1405, 1406, 1888, 1900})
        return w, c_main["id"], c_rsv1["id"], nodes


class ManagedSharedVlessConvergeTest(_ManagedWatcherBase):
    def test_healthy_managed_chain_keeps_diversity_while_failing_managed_chain_rescues(self):
        w, cid_m, cid_r1, nodes = self._make_managed_pair()
        main_ref = chains_model.find(self.data, cid_m)["hops"][0]["ref"]
        rsv_ref = chains_model.find(self.data, cid_r1)["hops"][0]["ref"]
        self.assertNotEqual(main_ref, rsv_ref)
        rsv_port = next(n["port"] for n in nodes if n["sid"] == rsv_ref)
        self.rt.alive[rsv_port] = 25

        with mock.patch.object(chains_model, "system_tun_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "reserve_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               side_effect=lambda slot=1, get=None: {"enabled": True, "stored": True, "default_all": False}), \
             mock.patch.object(chains_model, "system_tun_on", return_value=True):
            # Both Main and Reserve 1 are healthy -> Reserve 1 stabilizes and emits signal
            w._put(cid_m, running=True, ok=True, hops=[True, True], error="",
                   par={"0": [{"sid": main_ref, "ok": True, "active": True}]})
            w._put(cid_r1, running=True, ok=True, hops=[True, True], error="", via=rsv_port,
                   par={"0": [{"sid": rsv_ref, "ok": True, "active": True}]})
            self.clock.now = 100.0
            w._shared_vless_signals(self.data, nodes)
            self.clock.now = 120.0
            emitted = w._shared_vless_signals(self.data, nodes)
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0]["sid"], rsv_ref)

            # 1) Healthy managed Main must NOT converge onto Reserve 1's VLESS (preserves diversity)
            res_healthy = w._shared_vless_converge(self.data, nodes, {"apps": []})
            self.assertIsNone(res_healthy)
            self.assertEqual(chains_model.find(self.data, cid_m)["hops"][0]["ref"], main_ref)

            # 2) Now Main fails (down / error) -> _shared_vless_converge rescues it onto Reserve 1's proven VLESS
            w._put(cid_m, running=False, ok=False, hops=[False, None], error="bridge1: dead")
            res_rescue = w._shared_vless_converge(self.data, nodes, {"apps": []})
            self.assertIsNotNone(res_rescue)
            self.assertEqual(res_rescue["cid"], cid_m)
            self.assertEqual(res_rescue["target_sid"], rsv_ref)
            self.assertEqual(chains_model.find(self.data, cid_m)["hops"][0]["ref"], rsv_ref)

    def test_degraded_primary_hop1_in_managed_triple_vless_rescues_from_peer_e2e(self):
        """Even without a Reserve signal (e.g. Main 1 healthy -> Reserve 1 primary hop 1 degraded),
        a failing/degraded triple_vless_awg chain rescues onto an e2e-confirmed peer VLESS."""
        w, cid_m, cid_r1, nodes = self._make_managed_pair()
        main_ref = chains_model.find(self.data, cid_m)["hops"][0]["ref"]
        rsv_ref = chains_model.find(self.data, cid_r1)["hops"][0]["ref"]
        main_port = next(n["port"] for n in nodes if n["sid"] == main_ref)
        self.rt.alive[main_port] = 20

        with mock.patch.object(chains_model, "system_tun_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "reserve_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               side_effect=lambda slot=1, get=None: {"enabled": True, "stored": True, "default_all": False}), \
             mock.patch.object(chains_model, "system_tun_on", return_value=True):
            # Main 1 is healthy and e2e-confirmed on main_ref for > SHARED_VLESS_CONVERGE_HOLD_S
            w._put(cid_m, running=True, ok=True, hops=[True, True], error="", via=main_port,
                   par={"0": [{"sid": main_ref, "ok": True, "active": True}]})
            # Reserve 1 is degraded: primary hop-1 ref failed in par[0]
            w._put(cid_r1, running=True, ok=True, hops=[True, True], error="",
                   par={"0": [{"sid": rsv_ref, "ok": False, "active": False}]})

            self.clock.now = 100.0
            # First pass records e2e_ready for Main 1; hold time not yet met
            self.assertIsNone(w._shared_vless_converge(self.data, nodes, {"apps": []}))

            # After hold time elapses, degraded Reserve 1 rescues onto Main 1's proven working VLESS
            self.clock.now = 115.0
            res = w._shared_vless_converge(self.data, nodes, {"apps": []})
            self.assertIsNotNone(res)
            self.assertEqual(res["cid"], cid_r1)
            self.assertEqual(res["target_sid"], main_ref)
            self.assertEqual(res["reason"], "managed_vless_rescue")
            self.assertEqual(chains_model.find(self.data, cid_r1)["hops"][0]["ref"], main_ref)

    def test_non_vless_managed_mode_remains_skipped_in_shared_vless_converge(self):
        w, cid_m, cid_r1, nodes = self._make_managed_pair()
        rsv_ref = chains_model.find(self.data, cid_r1)["hops"][0]["ref"]
        rsv_port = next(n["port"] for n in nodes if n["sid"] == rsv_ref)
        main_ref_before = chains_model.find(self.data, cid_m)["hops"][0]["ref"]

        with mock.patch.object(chains_model, "system_tun_mode", return_value="triple_awg_awg"), \
             mock.patch.object(chains_model, "reserve_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(chains_model, "reserve_settings",
                               side_effect=lambda slot=1, get=None: {"enabled": True, "stored": True, "default_all": False}), \
             mock.patch.object(chains_model, "system_tun_on", return_value=True):
            w._put(cid_m, running=False, ok=False, error="awg down")
            w._put(cid_r1, running=True, ok=True, hops=[True, True], error="", via=rsv_port,
                   par={"0": [{"sid": rsv_ref, "ok": True, "active": True}]})
            self.clock.now = 100.0
            w._shared_vless_signals(self.data, nodes)
            self.clock.now = 120.0
            w._shared_vless_signals(self.data, nodes)

            res = w._shared_vless_converge(self.data, nodes, {"apps": []})
            self.assertIsNone(res)
            self.assertEqual(chains_model.find(self.data, cid_m)["hops"][0]["ref"], main_ref_before)


class ManagedRepickHop1Test(_ManagedWatcherBase):
    def test_repick_hop1_prefers_distinct_healthy_vless_over_peer_vless(self):
        w, cid_m, cid_r1, nodes = self._make_managed_pair()
        c_main = chains_model.find(self.data, cid_m)
        c_rsv1 = chains_model.find(self.data, cid_r1)

        # Configure clear non-overlapping roles:
        # Main primary VLESS-1 (dead), Reserve 1 uses VLESS-4 (fast, 15ms, proven working in pref),
        # VLESS-2 is distinct/unused by Reserve 1 (alive, 50ms).
        c_main["hops"][0]["ref"] = "VLESS-1"
        c_main["hops"][0]["pool"] = ["VLESS-1", "VLESS-2", "VLESS-4"]
        c_main["hops"][0]["parallel"] = ["VLESS-2"]
        c_rsv1["hops"][0]["ref"] = "VLESS-4"
        c_rsv1["hops"][0]["parallel"] = ["VLESS-5", "VLESS-6"]
        self.save(self.data)
        c_main = chains_model.find(self.data, cid_m)

        self.rt.alive = {1402: 50, 1404: 15}
        self.rt.par_ports_alive.clear()

        with mock.patch.object(chains_model, "system_tun_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "reserve_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(w, "_preferred_vless_sids", return_value=["VLESS-4"]):
            port = w._repick_hop1(self.data, c_main, nodes, {"apps": []})
            self.assertEqual(port, 1402)
            self.assertEqual(chains_model.find(self.data, cid_m)["hops"][0]["ref"], "VLESS-2")

    def test_repick_hop1_falls_back_to_proven_working_peer_vless_when_no_distinct_candidate(self):
        w, cid_m, cid_r1, nodes = self._make_managed_pair()
        c_main = chains_model.find(self.data, cid_m)
        c_rsv1 = chains_model.find(self.data, cid_r1)

        # VLESS-1 (main primary) and VLESS-2 (distinct) are both dead.
        # Only peer-used VLESS-4 (proven working in pref, 80ms) and VLESS-5 (unproven peer-used, 20ms) answer.
        c_main["hops"][0]["ref"] = "VLESS-1"
        c_main["hops"][0]["pool"] = ["VLESS-1", "VLESS-2", "VLESS-4", "VLESS-5"]
        c_rsv1["hops"][0]["ref"] = "VLESS-4"
        c_rsv1["hops"][0]["parallel"] = ["VLESS-5"]
        self.save(self.data)
        c_main = chains_model.find(self.data, cid_m)

        self.rt.alive = {1404: 80, 1405: 20}
        self.rt.par_ports_alive.clear()

        with mock.patch.object(chains_model, "system_tun_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "reserve_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(w, "_preferred_vless_sids", return_value=["VLESS-4"]):
            port = w._repick_hop1(self.data, c_main, nodes, {"apps": []})
            # Must pick proven working peer VLESS-4 instead of unproven VLESS-5 or returning None
            self.assertEqual(port, 1404)
            self.assertEqual(chains_model.find(self.data, cid_m)["hops"][0]["ref"], "VLESS-4")

    def test_repick_hop1_last_resort_rescues_previously_bad_marked_preferred_vless(self):
        w, cid_m, cid_r1, nodes = self._make_managed_pair()
        c_main = chains_model.find(self.data, cid_m)
        c_rsv1 = chains_model.find(self.data, cid_r1)

        c_main["hops"][0]["ref"] = "VLESS-1"
        c_main["hops"][0]["pool"] = ["VLESS-1", "VLESS-2", "VLESS-4"]
        c_rsv1["hops"][0]["ref"] = "VLESS-4"
        self.save(self.data)
        c_main = chains_model.find(self.data, cid_m)

        # Previously VLESS-4 was marked bad on Main; now VLESS-1 & VLESS-2 are dead and only VLESS-4 works
        w._bad_bridges.setdefault(cid_m, {})["VLESS-4"] = self.clock()
        self.rt.alive = {1404: 35}
        self.rt.par_ports_alive.clear()

        with mock.patch.object(chains_model, "system_tun_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "reserve_mode", return_value="triple_vless_awg"), \
             mock.patch.object(chains_model, "main_reserve_shared_vless_enabled", return_value=True), \
             mock.patch.object(w, "_preferred_vless_sids", return_value=["VLESS-4"]):
            port = w._repick_hop1(self.data, c_main, nodes, {"apps": []})
            self.assertEqual(port, 1404)
            self.assertEqual(chains_model.find(self.data, cid_m)["hops"][0]["ref"], "VLESS-4")
            self.assertNotIn("VLESS-4", w._bad_bridges.get(cid_m) or {})


class Hop0ViaPortsFilteringTest(_ManagedWatcherBase):
    def test_build_hop0_via_ports_filters_stopped_transitioning_held_bad_and_failed_entries(self):
        nodes = [
            tcm.node("VLESS-1", 1401, "v1", proto="vless", running=True),
            tcm.node("VLESS-2", 1402, "v2", proto="vless", running=True),
            tcm.node("VLESS-3", 1403, "v3", proto="vless", running=False),
            tcm.node("VLESS-4", 1404, "v4", proto="vless", running=True, transitioning=True),
            tcm.node("VLESS-5", 1405, "v5", proto="vless", running=True),  # watcher_hold
            tcm.node("VLESS-6", 1406, "v6", proto="vless", running=True),  # bad bridge
            tcm.node("VLESS-7", 1407, "v7", proto="vless", running=True),  # prev par dead
            tcm.node("VLESS-8", 1408, "v8", proto="vless", running=True, error="failed"),
        ]
        hops = [
            {"kind": "proxy", "ref": "VLESS-1", "auto": True,
             "pool": [f"VLESS-{i}" for i in range(1, 9)],
             "parallel": [f"VLESS-{i}" for i in range(2, 9)]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True, "pool": ["AWG-Exit-1"]},
        ]
        d = tmm._main_chain_data(hops, port=1888)
        cid = d["chains"][0]["id"]
        w = self.make(d, nodes=nodes)
        w._bad_bridges.setdefault(cid, {})["VLESS-6"] = self.clock()
        w._put(cid, par={"0": [
            {"sid": "VLESS-1", "ok": True},
            {"sid": "VLESS-2", "ok": True},
            {"sid": "VLESS-7", "ok": False},
        ]})

        par0_items = [
            ("VLESS-2", "socket:1402"),
            ("VLESS-3", "socket:1403"),
            ("VLESS-4", "socket:1404"),
            ("VLESS-5", "socket:1405"),
            ("VLESS-6", "socket:1406"),
            ("VLESS-7", "socket:1407"),
            ("VLESS-8", "socket:1408"),
            ("VLESS-MISSING", "socket:1409"),
        ]
        with mock.patch.object(chains_model, "watcher_hold",
                               side_effect=lambda sid: "hold" if sid == "VLESS-5" else ""):
            ports = w._build_hop0_via_ports(cid, 1401, par0_items, nodes)
        # Primary 1401 first, plus ONLY ready VLESS-2 (1402)
        self.assertEqual(ports, [1401, 1402])

        # If primary node is stopped, it is omitted and only running parallel entries remain
        nodes_stopped_primary = [dict(n, running=(False if n["sid"] == "VLESS-1" else n["running"])) for n in nodes]
        with mock.patch.object(chains_model, "watcher_hold",
                               side_effect=lambda sid: "hold" if sid == "VLESS-5" else ""):
            ports_no_primary = w._build_hop0_via_ports(cid, 1401, par0_items, nodes_stopped_primary)
        self.assertEqual(ports_no_primary, [1402])

    def test_step_passes_only_ready_hop0_via_ports_to_private_awg(self):
        nodes = [
            tcm.node("VLESS-1", 1401, "v1", proto="vless", running=True),
            tcm.node("VLESS-2", 1402, "v2", proto="vless", running=True),
            tcm.node("VLESS-3", 1403, "v3", proto="vless", running=True),  # will be on watcher_hold
            tcm.node("VLESS-4", 1404, "v4", proto="vless", running=False),  # stopped
            tcm.node("AWG-Exit-1", 1601, "ex1", proto="amneziawg", running=False),
        ]
        hops = [
            {"kind": "proxy", "ref": "VLESS-1", "auto": True,
             "pool": ["VLESS-1", "VLESS-2", "VLESS-3", "VLESS-4"],
             "parallel": ["VLESS-2", "VLESS-3", "VLESS-4"]},
            {"kind": "proxy", "ref": "AWG-Exit-1", "auto": True, "reserve": True, "pool": ["AWG-Exit-1"]},
        ]
        d = tmm._main_chain_data(hops, port=1888)
        w = self.make(d, nodes=nodes)
        w.awg_factory = lambda chain_dir, name: _ViaPortsFakeAWG(self.awgs, chain_dir, name)
        self.rt.alive.update({1401: 20, 1402: 25, 1403: 30, 1888: 60})

        with mock.patch.object(chains_model, "watcher_hold",
                               side_effect=lambda sid: "hold" if sid == "VLESS-3" else ""):
            self.assertEqual(self._run_step(w), "done")

        self.assertEqual(len(self.awgs), 1)
        self.assertEqual(self.awgs[0].via_ports, [1401, 1402])


def _build_socks5_udp_pkt(ip: str, port: int, payload: bytes) -> bytes:
    return b"\x00\x00\x00\x01" + socket.inet_aton(ip) + struct.pack("!H", port) + payload


class _MockSocks5UdpServer:
    """Minimal in-memory SOCKS5 UDP ASSOCIATE server supporting ok / blackhole modes."""

    def __init__(self, tag: str, mode: str = "ok") -> None:
        self.tag = tag
        self._lock = threading.Lock()
        self._mode = mode
        self._stop = threading.Event()
        self._srv: Optional[socket.socket] = None
        self._socks: set[socket.socket] = set()
        self.port = 0

    def start(self) -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(16)
        s.settimeout(0.05)
        self.port = s.getsockname()[1]
        self._srv = s
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self.port

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self._mode = mode

    def stop(self) -> None:
        self._stop.set()
        srv, self._srv = self._srv, None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        with self._lock:
            socks = list(self._socks)
            self._socks.clear()
        for s in socks:
            try:
                s.close()
            except OSError:
                pass

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            srv = self._srv
            if srv is None:
                break
            try:
                cli, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(cli,), daemon=True).start()

    def _handle(self, cli: socket.socket) -> None:
        with self._lock:
            self._socks.add(cli)
        udp = None
        try:
            cli.settimeout(2.0)
            hdr = cli.recv(16)
            if not hdr or hdr[0] != 5:
                return
            cli.sendall(b"\x05\x00")
            req = cli.recv(64)
            if len(req) < 4 or req[1] != 3:
                return
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind(("127.0.0.1", 0))
            uport = udp.getsockname()[1]
            with self._lock:
                self._socks.add(udp)
            cli.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", uport))
            cli.settimeout(None)
            while not self._stop.is_set():
                r, _, _ = select.select([cli, udp], [], [], 0.05)
                for s in r:
                    if s is cli:
                        if not cli.recv(64):
                            return
                    elif s is udp:
                        pkt, addr = udp.recvfrom(65535)
                        with self._lock:
                            mode = self._mode
                        if mode == "ok":
                            udp.sendto(pkt[:10] + f"{self.tag}:".encode("ascii") + pkt[10:], addr)
        except OSError:
            pass
        finally:
            for s in (cli, udp):
                if s is not None:
                    with self._lock:
                        self._socks.discard(s)
                    try:
                        s.close()
                    except OSError:
                        pass


def _open_client_udp_assoc(mux_port: int) -> tuple[socket.socket, socket.socket, tuple[str, int]]:
    tcp = socket.create_connection(("127.0.0.1", mux_port), timeout=2.0)
    tcp.settimeout(2.0)
    tcp.sendall(b"\x05\x01\x00")
    assert tcp.recv(2) == b"\x05\x00"
    tcp.sendall(b"\x05\x03\x00\x01\x00\x00\x00\x00\x00\x00")
    rep = tcp.recv(10)
    assert len(rep) == 10 and rep[1] == 0
    uport = struct.unpack("!H", rep[8:10])[0]
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    udp.settimeout(1.0)
    return tcp, udp, ("127.0.0.1", uport)


class UdpBridgeMuxBackoffTest(unittest.TestCase):
    def test_effective_blackhole_timeout_progression_cap_and_resets(self):
        mux = UdpBridgeMux(
            [1401, 1402, 1403],
            blackhole_timeout_s=DEFAULT_BLACKHOLE_TIMEOUT_S,
            blackhole_max_timeout_s=DEFAULT_BLACKHOLE_MAX_TIMEOUT_S,
        )
        # First full cycle across 3 upstreams (switches 0, 1, 2) stays fast at base DEFAULT_BLACKHOLE_TIMEOUT_S (6.0s)
        for consec in (0, 1, 2):
            mux._consec_blackhole_switches = consec
            self.assertAlmostEqual(mux.effective_blackhole_timeout_s(), DEFAULT_BLACKHOLE_TIMEOUT_S)

        # After 1 full cycle (3 switches with 0 rx) -> 2x; 2 cycles (6) -> 4x; 3+ cycles (9+) -> capped at 30.0s
        b = DEFAULT_BLACKHOLE_TIMEOUT_S
        cap = DEFAULT_BLACKHOLE_MAX_TIMEOUT_S
        for consec, expected in (
            (3, min(cap, b * 2)),
            (5, min(cap, b * 2)),
            (6, min(cap, b * 4)),
            (9, min(cap, b * 8)),
            (12, cap),
            (300, cap),
        ):
            mux._consec_blackhole_switches = consec
            self.assertAlmostEqual(mux.effective_blackhole_timeout_s(), expected)
            self.assertAlmostEqual(mux.stats()["effective_blackhole_timeout_s"], expected)
            self.assertEqual(mux.stats()["consec_blackhole_switches"], consec)

        # Manual reset restores base DEFAULT_BLACKHOLE_TIMEOUT_S immediately
        mux.reset_blackhole_backoff()
        self.assertEqual(mux.stats()["consec_blackhole_switches"], 0)
        self.assertAlmostEqual(mux.effective_blackhole_timeout_s(), DEFAULT_BLACKHOLE_TIMEOUT_S)

        # update_upstreams resets backoff counter & updates ports
        mux._consec_blackhole_switches = 9
        self.assertAlmostEqual(mux.effective_blackhole_timeout_s(), min(cap, b * 8))
        updated = mux.update_upstreams([1501, 1502])
        self.assertEqual(updated, [1501, 1502])
        self.assertEqual(mux.stats()["consec_blackhole_switches"], 0)
        self.assertAlmostEqual(mux.effective_blackhole_timeout_s(), DEFAULT_BLACKHOLE_TIMEOUT_S)

    def test_live_fast_first_failover_when_healthy_backup_exists(self):
        s0 = _MockSocks5UdpServer("S0", mode="blackhole")
        s1 = _MockSocks5UdpServer("S1", mode="ok")
        s0.start()
        s1.start()

        base_s = 0.35
        mux = UdpBridgeMux(
            [s0.port, s1.port],
            allowed_dests=[("185.183.33.11", 51820)],
            blackhole_timeout_s=base_s,
            blackhole_min_tx=2,
            bad_cooldown_s=5.0,
            failback_interval_s=60.0,
        )
        mport = mux.start()
        tcp = udp = None
        try:
            tcp, udp, dst = _open_client_udp_assoc(mport)
            pkt = lambda body: _build_socks5_udp_pkt("185.183.33.11", 51820, body)

            t0 = time.monotonic()
            got_s1 = False
            deadline = t0 + 2.0
            seq = 0
            while time.monotonic() < deadline:
                udp.sendto(pkt(f"k{seq}".encode()), dst)
                seq += 1
                udp.settimeout(0.1)
                try:
                    data, _ = udp.recvfrom(4096)
                    if data[10:].startswith(b"S1:"):
                        got_s1 = True
                        break
                except socket.timeout:
                    pass
            elapsed = time.monotonic() - t0
            self.assertTrue(got_s1, f"expected fast failover to healthy S1, stats={mux.stats()}")
            self.assertLess(elapsed, 1.2, f"initial failover to healthy backup took too long: {elapsed:.3f}s")
            self.assertEqual(mux.active_port, s1.port)
            # Receiving a reply from S1 immediately reset consec_blackhole_switches back to 0
            self.assertEqual(mux.stats()["consec_blackhole_switches"], 0)
            self.assertAlmostEqual(mux.effective_blackhole_timeout_s(), base_s)
        finally:
            for x in (udp, tcp):
                if x:
                    x.close()
            mux.stop()
            s0.stop()
            s1.stop()

    def test_live_fast_first_switch_then_exponential_backoff_and_rx_reset(self):
        s0 = _MockSocks5UdpServer("S0", mode="blackhole")
        s1 = _MockSocks5UdpServer("S1", mode="blackhole")
        s0.start()
        s1.start()

        switch_times: list[tuple[float, int, int, str]] = []
        base_s = 0.35
        mux = UdpBridgeMux(
            [s0.port, s1.port],
            allowed_dests=[("185.183.33.11", 51820)],
            blackhole_timeout_s=base_s,
            blackhole_max_timeout_s=2.0,
            blackhole_min_tx=2,
            bad_cooldown_s=0.5,
            failback_interval_s=60.0,
            on_switch=lambda a, b, r: switch_times.append((time.monotonic(), a, b, r)),
        )
        mport = mux.start()
        tcp = udp = None
        try:
            tcp, udp, dst = _open_client_udp_assoc(mport)
            pkt = lambda body: _build_socks5_udp_pkt("185.183.33.11", 51820, body)

            # Drive continuous TX while BOTH upstreams blackhole until 3 blackhole switches happen:
            # - Switch 1 (S0 -> S1): cycle 0 -> fast ~base_s (0.35s)
            # - Switch 2 (S1 -> S0): cycle 0 -> fast ~base_s (0.35s), completes full 2-upstream cycle
            # - Switch 3 (S0 -> S1): cycle 1 -> backed off ~2*base_s (0.70s)
            t_start = time.monotonic()
            deadline = t_start + 5.0
            seq = 0
            while len(switch_times) < 3 and time.monotonic() < deadline:
                udp.sendto(pkt(f"p{seq}".encode()), dst)
                seq += 1
                time.sleep(0.08)

            self.assertGreaterEqual(len(switch_times), 3, f"switches={switch_times}, stats={mux.stats()}")
            dt_first = switch_times[0][0] - t_start
            dt_second = switch_times[1][0] - switch_times[0][0]
            dt_third = switch_times[2][0] - switch_times[1][0]

            # Initial failover is fast (not slowed by backoff)
            self.assertLess(dt_first, 1.0, f"first failover too slow: {dt_first:.3f}s")
            # Third switch (after full 2-upstream cycle) is backed off (~2x base_s = 0.70s > base_s)
            self.assertGreaterEqual(dt_third, base_s * 1.5,
                                    f"expected backoff on 3rd switch: dt1={dt_first:.3f}, dt2={dt_second:.3f}, dt3={dt_third:.3f}")
            self.assertGreaterEqual(mux.stats()["consec_blackhole_switches"], 3)
            self.assertGreaterEqual(mux.effective_blackhole_timeout_s(), base_s * 2.0)

            # Now recover BOTH upstreams -> first valid RX immediately resets backoff to fast base_s
            s0.set_mode("ok")
            s1.set_mode("ok")
            got_reply = False
            rx_deadline = time.monotonic() + 2.0
            while time.monotonic() < rx_deadline:
                udp.sendto(pkt(b"recover"), dst)
                try:
                    data, _ = udp.recvfrom(4096)
                    if b":recover" in data:
                        got_reply = True
                        break
                except socket.timeout:
                    pass
            self.assertTrue(got_reply, f"expected recovery reply, stats={mux.stats()}")
            self.assertEqual(mux.stats()["consec_blackhole_switches"], 0)
            self.assertAlmostEqual(mux.effective_blackhole_timeout_s(), base_s)
        finally:
            for x in (udp, tcp):
                if x:
                    x.close()
            mux.stop()
            s0.stop()
            s1.stop()


if __name__ == "__main__":
    unittest.main()
