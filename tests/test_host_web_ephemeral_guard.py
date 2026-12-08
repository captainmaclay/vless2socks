"""vless2socks/ephemeral_guard.py (webui_proto/docs/EPHEMERAL_GUARD.md): the pure logic on made-up tables, one
live read-only GetExtendedTcpTable call, and a SetTcpEntry check on the test's OWN sockets (127.0.0.1:47600-47699)
only when the process is an administrator. No real connection of the running app is touched.

    .venv\\Scripts\\python.exe -m unittest tests.test_host_web_ephemeral_guard
"""

import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from vless2socks import ephemeral_guard as eg  # noqa: E402
from vless2socks.ephemeral_guard import Conn  # noqa: E402

E, L, TW = eg.ESTABLISHED, eg.LISTEN, eg.TIME_WAIT
APP = Path(tempfile.gettempdir()) / "v2s_eg_test_app"
FRONT, UNIT, DIRECT, MIHOMO, ALIEN = 101, 102, 103, 104, 900
EXE = {FRONT: APP / "bin" / "xray.exe", UNIT: APP / "bin" / "xray.exe", DIRECT: APP / "bin" / "xray-direct.exe",
       MIHOMO: APP / "bin" / "mihomo.exe", ALIEN: Path(r"C:\Other\xray.exe")}
OURS = {FRONT: {"image": "xray", "xray": True, "role": "chain-1.front"},
        UNIT: {"image": "xray", "xray": True, "role": "chain-1.unit-1"},
        DIRECT: {"image": "xray-direct", "xray": True, "role": "xray-direct :1017"},
        MIHOMO: {"image": "mihomo", "xray": False, "role": "mihomo"}}


def lo_pair(cli_pid, cport, srv_pid, sport, state=E):
    """Both rows of one loopback connection: client (ephemeral) and server (listen port)."""
    return [Conn(4, state, "127.0.0.1", cport, "127.0.0.1", sport, cli_pid),
            Conn(4, state, "127.0.0.1", sport, "127.0.0.1", cport, srv_pid)]


def listens():
    return [Conn(4, L, "127.0.0.1", 1916, "0.0.0.0", 0, UNIT), Conn(4, L, "127.0.0.1", 1017, "0.0.0.0", 0, DIRECT),
            Conn(4, L, "127.0.0.1", 10199, "0.0.0.0", 0, UNIT), Conn(4, L, "127.0.0.1", 7000, "0.0.0.0", 0, ALIEN),
            Conn(4, L, "127.0.0.1", 7001, "0.0.0.0", 0, MIHOMO)]


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class PureLogicTest(unittest.TestCase):
    def test_parse_dynamic_range(self):
        en = "Protocol tcp Dynamic Port Range\n---\nStart Port      : 49152\nNumber of Ports : 16384\n"
        ru = "Диапазон динамических портов\n---\nНачальный порт  : 10000\nЧисло портов    : 5000\n"
        self.assertEqual(eg.parse_dynamic_range(en), (49152, 16384))
        self.assertEqual(eg.parse_dynamic_range(ru), (10000, 5000))
        self.assertEqual(eg.parse_dynamic_range("garbage"), eg.DEFAULT_RANGE)
        self.assertEqual(eg.parse_dynamic_range("a : 65000\nb : 9000"), eg.DEFAULT_RANGE)   # past 65535

    def test_levels(self):
        self.assertEqual((eg.WARN_PCT, eg.ACT_PCT, eg.CRITICAL_PCT), (60.0, 75.0, 90.0))
        for pct, lvl in ((0, "ok"), (59.9, "ok"), (60, "warn"), (74.9, "warn"), (75, "act"), (89.9, "act"),
                         (90, "critical"), (100, "critical")):
            self.assertEqual(eg.level_for(pct), lvl, pct)

    def test_classify_unique_ports_range_and_bound(self):
        rows = listens() + lo_pair(FRONT, 50000, UNIT, 1916) + lo_pair(FRONT, 50001, UNIT, 1916)
        rows += [Conn(4, TW, "127.0.0.1", 50002, "127.0.0.1", 1916, 0),
                 Conn(6, E, "::1", 50000, "::1", 80, ALIEN),                       # other family: own port
                 Conn(4, E, "10.0.0.2", 40000, "1.1.1.1", 443, ALIEN)]             # below the range
        s = eg.classify(rows, (49152, 16384), OURS)
        self.assertEqual(s["used"], 4)
        self.assertEqual(s["by_state"], {"ESTABLISHED": 3, "TIME_WAIT": 1})
        self.assertEqual(s["ours_by_pid"], {FRONT: 2})
        self.assertIsNone(s["bound"])
        bound = {UNIT: [(4, 60000 + i) for i in range(10)] + [(4, 50000)],      # 50000 is already counted
                 ALIEN: [(6, 61000 + i) for i in range(6)] + [(4, 1000)]}          # 1000: below the range
        s2 = eg.classify(rows, (49152, 16384), OURS, bound=bound)
        self.assertEqual((s2["used"], s2["bound"], s2["bound_extra"], s2["ours_by_pid"][UNIT]), (20, 17, 16, 10))
        self.assertEqual(s2["by_state"]["BOUND"], 17)
        s3 = eg.classify(rows, (50000, 4), OURS, bound={ALIEN: [(4, 50003)]})
        self.assertEqual((s3["used"], s3["pct"], s3["level"]), (4, 100.0, "critical"))

    def test_parse_bound(self):
        text = "17812 65531 0.0.0.0\r\n17812 65530 192.168.1.199\n900 60000 ::\nbad line\n"
        self.assertEqual(eg.parse_bound(text), {17812: [(4, 65531), (4, 65530)], 900: [(6, 60000)]})

    def test_our_process_by_path_not_by_image(self):
        self.assertEqual(eg.our_process(str(APP / "bin" / "xray.exe"), APP), {"image": "xray", "xray": True})
        self.assertEqual(eg.our_process(str(APP / "bin" / "xray-direct.exe"), APP)["xray"], True)
        self.assertEqual(eg.our_process(str(APP / ".venv" / "Scripts" / "pythonw.exe"), APP)["xray"], False)
        self.assertIsNone(eg.our_process(r"C:\Other\xray.exe", APP))                 # same image, other folder
        self.assertIsNone(eg.our_process(str(APP) + "_evil\\xray.exe", APP))          # prefix of the folder name
        self.assertIsNone(eg.our_process(str(APP / "bin" / "chrome.exe"), APP))
        self.assertIsNone(eg.our_process("", APP))

    def _many(self, n, cli=FRONT, srv=UNIT, sport=1916, base=50000):
        rows = []
        for i in range(n):
            rows += lo_pair(cli, base + i, srv, sport)
        return rows

    def test_candidates_keep_oldest_surplus_and_age(self):
        rows = listens() + self._many(10)
        now = 10_000.0
        fs = {c.key: now - 1000 + c.lport % 1000 for c in rows}          # lower port = older
        got = eg.pick_candidates(rows, OURS, fs, now, keep=4, min_age=0)
        self.assertEqual(sorted(c.lport for c in got), list(range(50000, 50006)))       # 6 oldest beyond 4
        self.assertTrue(all(c.pid == FRONT and c.rport == 1916 for c in got))           # client rows only
        young = {k: now - 10 for k in fs}
        self.assertEqual(eg.pick_candidates(rows, OURS, young, now, keep=4, min_age=300), [])
        self.assertEqual(len(eg.pick_candidates(rows, OURS, fs, now, keep=4, min_age=0, cap=2)), 2)
        self.assertEqual(eg.pick_candidates(rows, OURS, fs, now, keep=10, min_age=0), [])

    def test_candidates_never_touch_foreign_external_protected(self):
        now = 10_000.0
        rows = listens()
        rows += self._many(8, cli=FRONT, srv=UNIT, sport=10199, base=50100)           # IPC port
        rows += self._many(8, cli=FRONT, srv=ALIEN, sport=7000, base=50200)           # server not ours
        rows += self._many(8, cli=ALIEN, srv=UNIT, sport=1916, base=50300)            # client not ours
        rows += self._many(8, cli=MIHOMO, srv=UNIT, sport=1916, base=50400)           # client not xray
        rows += self._many(8, cli=FRONT, srv=MIHOMO, sport=7001, base=50500)          # server not xray
        rows += [Conn(4, E, "192.168.1.5", 50600 + i, "8.8.8.8", 443, DIRECT) for i in range(8)]   # external
        rows += [Conn(4, E, "127.0.0.1", 50700 + i, "8.8.8.8", 443, DIRECT) for i in range(8)]     # one side out
        rows += [Conn(6, E, "::1", 50800 + i, "::1", 1916, FRONT) for i in range(8)]               # IPv6
        rows += self._many(8, cli=FRONT, srv=UNIT, sport=1916, base=50900)
        for c in self._many(8, cli=FRONT, srv=UNIT, sport=1916, base=51000):
            rows.append(Conn(c.family, TW, c.laddr, c.lport, c.raddr, c.rport, c.pid))  # not ESTABLISHED
        fs = {c.key: 0.0 for c in rows}
        got = eg.pick_candidates(rows, OURS, fs, now, keep=2, min_age=0)
        self.assertEqual(sorted(c.lport for c in got), list(range(50900, 50906)))
        got = eg.pick_candidates(rows, OURS, fs, now, keep=2, min_age=0, protected=eg.PROTECTED_PORTS | {1916})
        self.assertEqual(got, [])

    def test_candidates_biggest_group_first(self):
        rows = listens() + self._many(5, sport=1916, base=50000) + self._many(20, cli=UNIT, srv=DIRECT,
                                                                                 sport=1017, base=51000)
        fs = {c.key: 0.0 for c in rows}
        got = eg.pick_candidates(rows, OURS, fs, 10_000.0, keep=2, min_age=0, cap=10)
        self.assertEqual(len(got), 10)
        self.assertTrue(all(c.pid == UNIT for c in got))

    def test_rate_limiter(self):
        clk = Clock()
        rl = eg.RateLimiter(120, clk)
        self.assertTrue(rl.hit("a"))
        self.assertFalse(rl.hit("a"))
        self.assertTrue(rl.hit("b"))
        clk.t += 119
        self.assertFalse(rl.ready("a"))
        clk.t += 1
        self.assertTrue(rl.hit("a"))


class GuardPassTest(unittest.TestCase):
    """Guard.pass_once with a made-up table, a fake SetTcpEntry and a fake clock."""

    @classmethod
    def setUpClass(cls):
        d = APP / "runtime" / "mods" / "chains" / "chain-1.front"
        d.mkdir(parents=True, exist_ok=True)
        (d / "pid").write_text(str(FRONT), encoding="ascii")

    def make(self, rows, admin, closer_rc=0, dry_run=False, size=100):
        self.clk = Clock()
        self.closed, self.reports, self.lines = [], [], []

        def closer(c):
            self.closed.append(c)
            return closer_rc
        g = eg.Guard(on_pressure=self.reports.append, dry_run=dry_run, interval_s=30, log=self.lines.append,
                     app_dir=APP, reader=lambda: rows, closer=closer, admin=admin, bound_probe_s=0,
                     clock=self.clk, file_log=False, exe_of=lambda pid: str(EXE.get(pid, "")))
        g._dyn = (50000, size)
        return g

    def pressure_rows(self, n=90):
        rows = listens()
        for i in range(n):
            rows += lo_pair(FRONT, 50000 + i, UNIT, 1916)
        return rows

    def test_admin_closes_after_min_age_and_rate_limit(self):
        g = self.make(self.pressure_rows(), admin=True)
        s = g.pass_once()                                              # all new: too young
        self.assertEqual((s["level"], s["action"]["candidates"], self.closed), ("critical", 0, []))
        self.clk.t += 60
        s = g.pass_once()                                              # rate limited (2 min)
        self.assertEqual(s["action"], {})
        self.clk.t += eg.MIN_AGE_S
        s = g.pass_once()
        self.assertEqual(len(self.closed), 90 - eg.KEEP_PER_GROUP)
        self.assertEqual(s["action"]["mode"], "close")
        self.assertTrue(all(c.pid == FRONT and c.rport == 1916 and c.laddr == "127.0.0.1" for c in self.closed))
        self.assertEqual(len(self.reports), 2)               # critical: on_pressure even after closing
        self.assertEqual(self.reports[-1]["culprits"][0]["pid"], FRONT)

    def test_access_denied_falls_back_to_report(self):
        g = self.make(self.pressure_rows(), admin=True, closer_rc=317)
        g.pass_once()
        self.clk.t += eg.MIN_AGE_S + eg.ACTION_EVERY_S
        s = g.pass_once()
        self.assertEqual(len(self.closed), 1)                 # stopped at the first denial
        self.assertEqual(s["action"]["mode"], "report")
        self.assertTrue(g.denied)
        self.clk.t += eg.ACTION_EVERY_S
        s = g.pass_once()
        self.assertEqual(len(self.closed), 1)                 # never tried again
        self.assertFalse(s["admin"])
        self.assertTrue(any("access denied" in x for x in self.lines))

    def test_no_admin_reports_and_never_closes(self):
        g = self.make(self.pressure_rows(), admin=False)
        g.pass_once()
        self.clk.t += eg.MIN_AGE_S + eg.ACTION_EVERY_S
        s = g.pass_once()
        self.assertEqual(self.closed, [])
        self.assertEqual(s["action"]["mode"], "report")
        self.assertGreater(s["action"]["candidates"], 0)
        r = self.reports[-1]
        self.assertEqual((r["culprits"][0]["role"], r["culprits"][0]["ports"]), ("chain-1.front", 90))

    def test_dry_run_closes_nothing(self):
        g = self.make(self.pressure_rows(), admin=True, dry_run=True)
        g.pass_once()
        self.clk.t += eg.MIN_AGE_S + eg.ACTION_EVERY_S
        s = g.pass_once()
        self.assertEqual(self.closed, [])
        self.assertEqual(s["action"]["mode"], "dry_run")
        self.assertTrue(any(x.startswith("ephemeral: dry_run: would close") for x in self.lines))

    def test_ok_level_no_action_no_spam_and_interval(self):
        g = self.make(self.pressure_rows(10), admin=True)
        for _ in range(5):
            s = g.pass_once()
            self.clk.t += 30
        self.assertEqual((s["level"], s["action"], self.lines, self.reports), ("ok", {}, [], []))
        self.assertEqual(g.next_pause(), 30)
        g = self.make(self.pressure_rows(65), admin=True)             # warn: logged once, faster passes
        for _ in range(5):
            s = g.pass_once()
            self.clk.t += 10
        self.assertEqual(s["level"], "warn")
        self.assertEqual(len(self.lines), 1)
        self.assertEqual(g.next_pause(), eg.FAST_INTERVAL_S)
        self.clk.t += eg.LOG_EVERY_S
        g.pass_once()
        self.assertEqual(len(self.lines), 2)                          # repeated after LOG_EVERY_S
        self.assertEqual(self.closed, [])

    def test_snapshot_of_guard(self):
        g = self.make(self.pressure_rows(10), admin=False)
        self.assertEqual(g.snapshot(), {})
        g.pass_once()
        s = g.snapshot()
        for key in ("pct", "level", "by_state", "culprits", "used", "size", "admin", "dry_run"):
            self.assertIn(key, s)

    def test_warn_runaway_chain_triggers_on_pressure(self):
        # 65% overall (warn level < ACT_PCT), but one chain xray holds >= RUNAWAY_CULPRIT_PORTS rows
        n = eg.RUNAWAY_CULPRIT_PORTS + 50
        rows = listens() + [Conn(4, E, "127.0.0.1", 50000 + i, "127.0.0.1", 1916, FRONT) for i in range(n)]
        g = self.make(rows, admin=False, size=int(n / 0.65))
        s = g.pass_once()
        self.assertEqual(s["level"], "warn")
        self.assertTrue(eg.has_runaway_chain(s["culprits"]))
        self.assertEqual(len(self.reports), 1)
        self.assertEqual(self.reports[0]["culprits"][0]["role"], "chain-1.front")
        self.assertEqual(self.reports[0]["culprits"][0]["ports"], n)

    def test_chains_console_ephemeral_pressure_restarts_runaway_at_warn(self):
        sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "mods", "chains")))
        import chains_console

        restarted = []

        class _FakeWatcher:
            def restart_chains(self, ids, why=""):
                restarted.append((list(ids), why))

        fake = chains_console.ChainsConsole.__new__(chains_console.ChainsConsole)
        fake.watcher = _FakeWatcher()
        # Non-runaway at warn -> ignored
        fake._ephemeral_pressure({
            "level": "warn", "pct": 65.0,
            "culprits": [{"role": "chain-30", "pid": 100, "ports": 500}],
        })
        self.assertEqual(restarted, [])
        # Runaway at warn -> restarted
        fake._ephemeral_pressure({
            "level": "warn", "pct": 73.1,
            "culprits": [{"role": "chain-30", "pid": 100, "ports": eg.RUNAWAY_CULPRIT_PORTS}],
        })
        self.assertEqual(len(restarted), 1)
        self.assertEqual(restarted[0][0], ["chain-30"])
        self.assertIn("reason=ephemeral:", restarted[0][1])
        # Non-runaway at critical -> still restarted (different chain, not rate-limited)
        fake._ephemeral_pressure({
            "level": "critical", "pct": 92.0,
            "culprits": [{"role": "chain-35.unit-1", "pid": 101, "ports": 400}],
        })
        self.assertEqual(len(restarted), 2)
        self.assertEqual(restarted[1][0], ["chain-35"])


class LiveReadOnlyTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_read_tcp_table_and_snapshot(self):
        rows = eg.read_tcp_table()
        self.assertGreater(len(rows), 0)
        self.assertTrue(all(isinstance(c, Conn) and 0 <= c.lport <= 65535 for c in rows[:200]))
        self.assertTrue(any(c.state == eg.LISTEN for c in rows))
        s = eg.snapshot()                                             # read-only pass, nothing closed
        self.assertGreater(s["size"], 0)
        self.assertEqual(s["action"], {})
        self.assertIn(s["level"], eg.LEVELS)


class LiveOwnSocketCloseTest(unittest.TestCase):
    """SetTcpEntry(DELETE_TCB) on the test's OWN loopback pair in 47600-47699 - administrators only."""

    @unittest.skipUnless(sys.platform == "win32" and eg.is_admin(), "needs an administrator")
    def test_close_own_pair(self):
        srv = cli = acc = None
        for sport in range(47600, 47650):
            try:
                srv = socket.socket()
                srv.bind(("127.0.0.1", sport))
                srv.listen(1)
                break
            except OSError:
                srv.close()
                srv = None
        self.assertIsNotNone(srv)
        try:
            for cport in range(47650, 47700):
                try:
                    cli = socket.socket()
                    cli.bind(("127.0.0.1", cport))
                    cli.connect(("127.0.0.1", sport))
                    break
                except OSError:
                    cli.close()
                    cli = None
            self.assertIsNotNone(cli)
            acc, _ = srv.accept()
            row = Conn(4, E, "127.0.0.1", cport, "127.0.0.1", sport, os.getpid())
            self.assertTrue(47600 <= row.lport <= 47699 and 47600 <= row.rport <= 47699)
            self.assertEqual(eg.set_tcp_delete(row), 0)
            acc.settimeout(3)
            with self.assertRaises(OSError):
                if acc.recv(1) == b"":
                    raise ConnectionResetError
        finally:
            for s in (acc, cli, srv):
                if s is not None:
                    s.close()


if __name__ == "__main__":
    unittest.main()
