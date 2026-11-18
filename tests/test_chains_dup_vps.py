""""Дублирование через VPS" in the runner of a chain with sub-chains (mods/chains/chains_units, 17.11.2026): udp_dup
of the chain started by keep() when dup_vps.json has the mode on for it (args of dup_vps_model.udp_dup_argv +
--stats-file + --parent-pid), restarted after an exit with a backoff, stopped when the mode goes off / the chain stops,
its stats file -> STATE "dup_vps"; the mode switched on / off on a running chain restarts the exit node. A fake Popen
(no process), the fakes of tests/test_chains_failover.py (no threads, no xray), a temp runtime dir.

Run: .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_chains_dup_vps
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "mods" / "chains"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import chains_units  # noqa: E402
from tests import test_chains_failover as tf  # noqa: E402
from vless2socks import dup_vps_model, udp_dup  # noqa: E402


class FakeProc:
    def __init__(self, cmd, log_path, cwd):
        self.cmd, self.log_path, self.cwd = list(cmd), Path(log_path), Path(cwd)
        self.rc = None
        self.pid = 4242
        self.terminated = self.killed = False

    def poll(self):
        return self.rc

    def terminate(self):
        self.terminated = True
        self.rc = 1

    def wait(self, timeout=None):
        return self.rc

    def kill(self):
        self.killed = True
        self.rc = 1


class DupRunnerTest(tf.RunnerBase):
    def setUp(self):
        self.make(chains=tf.service_chains())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.w.runtime_dir = lambda: Path(self.tmp.name)
        self.procs: list[FakeProc] = []

        def popen(cmd, log_path, cwd):
            p = FakeProc(cmd, log_path, cwd)
            self.procs.append(p)
            return p
        self.u._dup_popen = popen
        self.cfg = dict(dup_vps_model.gen_keys({"vps_host": "203.0.113.10", "chains": [self.cid()]}), enabled=True)
        self.u._dup_cfg = lambda: self.cfg
        self.add_subs(1)

    def keep(self):
        self.w.check()
        self.w.step()

    def run_(self):
        return self.u.runs[self.cid()]

    def dup_state(self):
        return self.state().get("dup_vps")

    def test_mode_on_starts_udp_dup_with_the_chain_ports(self):
        self.w.step()
        self.assertEqual(len(self.procs), 1, self.logs)
        p = self.procs[0]
        bridge = self.run_().bridge
        self.assertTrue(bridge)
        self.assertEqual(p.cmd[:3], [sys.executable, "-m", "vless2socks.udp_dup"])
        args = p.cmd[3:]
        self.assertEqual(args[:4], ["--listen", "127.0.0.1:51999", "--remote", "203.0.113.10:59401"])
        self.assertIn(f"socks5://127.0.0.1:{bridge}", args)
        stats = Path(self.tmp.name) / f"udp_dup_{self.cid()}.json"
        self.assertEqual(args[args.index("--stats-file") + 1], str(stats))
        self.assertEqual(args[args.index("--parent-pid") + 1], str(os.getpid()))
        self.assertEqual(p.cwd, ROOT)
        self.assertEqual(self.dup_state(), {"running": True, "error": None, "stats": None})
        stats.write_text(json.dumps({"alive": 2, "paths": [{"name": "p1", "alive": True}]}), encoding="utf-8")
        self.u.tick(self.cid())
        self.assertEqual(self.dup_state()["stats"]["alive"], 2)
        self.keep()                                                   # nothing changed: the same process
        self.assertEqual(len(self.procs), 1)
        self.assertEqual(self.host.restarts, [])                      # mode on at start: the node is not restarted

    def test_restarted_after_an_exit_with_a_backoff(self):
        self.w.step()
        cid = self.cid()
        self.procs[0].rc = 3
        self.u.tick(cid)
        st = self.dup_state()
        self.assertFalse(st["running"])
        self.assertIn("code 3", st["error"])
        self.assertEqual(len(self.procs), 1)
        self.clock.now += chains_units.DUP_BACKOFF_MIN_S - 0.5
        self.u.tick(cid)
        self.assertEqual(len(self.procs), 1)                          # still waiting
        self.clock.now += 1.0
        self.u.tick(cid)
        self.assertEqual(len(self.procs), 2)
        self.procs[1].rc = 1                                          # dies again: the pause doubles
        self.u.tick(cid)
        self.assertEqual(self.run_().dup_retry_at - self.clock.now, 2 * chains_units.DUP_BACKOFF_MIN_S)
        self.clock.now += 2 * chains_units.DUP_BACKOFF_MIN_S
        self.u.tick(cid)
        self.assertEqual(len(self.procs), 3)
        self.clock.now += chains_units.DUP_STABLE_S                   # a stable run resets the backoff
        self.u.tick(cid)
        self.assertEqual(self.run_().dup_fails, 0)
        self.assertTrue(self.dup_state()["running"])

    def test_spawn_failure_backs_off(self):
        def boom(cmd, log_path, cwd):
            raise OSError("no python")
        self.u._dup_popen = boom
        self.w.step()
        st = self.dup_state()
        self.assertFalse(st["running"])
        self.assertIn("no python", st["error"])
        self.assertEqual(self.run_().dup_fails, 1)

    def test_mode_off_stops_it_and_restarts_the_node_on_off(self):
        self.w.step()
        p = self.procs[0]
        port = self.run_().node[1]
        self.cfg = dict(self.cfg, chains=[])
        self.keep()
        self.assertTrue(p.terminated)
        self.assertIsNone(self.dup_state())
        self.assertEqual(self.host.restarts, [port])                  # its xray loses "dup-wg"
        self.cfg = dict(self.cfg, chains=[self.cid()], enabled=True)
        self.keep()
        self.assertEqual(len(self.procs), 2)
        self.assertEqual(self.host.restarts, [port, port])            # and gets it back

    def test_chain_stop_stops_udp_dup(self):
        self.w.step()
        p = self.procs[0]
        self.u.stop(self.cid())
        self.assertTrue(p.terminated)
        self.assertIsNone(self.dup_state())

    def test_mode_off_nothing_runs(self):
        self.cfg = dup_vps_model.default_settings()
        self.w.step()
        self.u.tick(self.cid())
        self.assertEqual(self.procs, [])
        self.assertIsNone(self.dup_state())

    def test_broken_model_means_off(self):
        def bad():
            raise ValueError("broken dup_vps.json")
        self.u._dup_cfg = bad
        self.w.step()
        self.assertEqual(self.procs, [])
        self.assertTrue(self.u.running(self.cid()))                   # the chain itself runs
        self.assertTrue(any("broken dup_vps.json" in m for m in self.logs))


class CommandTest(unittest.TestCase):
    def test_dev_and_frozen(self):
        self.assertEqual(chains_units.udp_dup_command(["--x"], frozen=False, executable="py.exe"),
                         ["py.exe", "-m", "vless2socks.udp_dup", "--x"])
        self.assertEqual(chains_units.udp_dup_command(["--x"], frozen=True, executable="v.exe"),
                         ["v.exe", "--udp-dup", "--x"])

    def test_pid_alive(self):
        self.assertTrue(udp_dup.pid_alive(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait(30)
        self.assertFalse(udp_dup.pid_alive(p.pid))


if __name__ == "__main__":
    unittest.main()
