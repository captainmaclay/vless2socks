"""TUN для приложений (vless2socks/app_tun.py): правила, группы fallback мода "Приложения", конфиг mihomo,
статус, помощник, задача планировщика (только моки: настоящие TUN, UAC и schtasks не вызываются)."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from vless2socks import app_tun as A


class ParseAppsTest(unittest.TestCase):
    def test_names_normalised(self):
        self.assertEqual(A.parse_apps("Discord, telegram.exe; Discord.exe"), ["Discord.exe", "telegram.exe"])
        self.assertEqual(A.parse_apps(r'"C:\Apps\Foo.exe"'), ["Foo.exe"])
        self.assertEqual(A.parse_apps(""), [])


class TunConfigTest(unittest.TestCase):
    def test_rules_and_outbounds(self):
        cfg = A.build_tun_config([A.AppRule(["Discord"], 1309), A.AppRule(["Telegram.exe"], 1015)], "happ-default-tun")
        self.assertEqual(cfg["rules"], [
            "PROCESS-NAME,Discord.exe,socks-1309",
            "PROCESS-NAME,Telegram.exe,socks-1015",
            "MATCH,out",
        ])
        names = {p["name"]: p for p in cfg["proxies"]}
        self.assertEqual(names["socks-1309"]["server"], "127.0.0.1")
        self.assertTrue(names["socks-1309"]["udp"])
        # прочий трафик - через прежний интерфейс (туннель Happ), а не в наш TUN и не мимо Happ
        self.assertEqual(names["out"]["interface-name"], "happ-default-tun")
        tun = cfg["tun"]
        self.assertTrue(tun["enable"] and tun["auto-route"])
        self.assertFalse(tun["auto-detect-interface"])
        self.assertEqual(tun["dns-mode"], "disabled")  # системный DNS не трогаем
        self.assertEqual(tun["device"], A.TUN_NAME)

    def test_routes_narrower_than_other_vpn(self):
        # Happ держит 0.0.0.0/1 + 128.0.0.0/1: наш /0 им проигрывал, и Discord в TUN не попадал
        routes = A.build_tun_config([A.AppRule(["Discord.exe"], 1309)], "x")["tun"]["route-address"]
        import ipaddress
        nets = [ipaddress.ip_network(r) for r in routes]
        self.assertTrue(all(n.prefixlen > 1 for n in nets))
        self.assertEqual(sum(n.num_addresses for n in nets), 2 ** 32)  # всё IPv4 пространство

    def test_traffic_report_from_real_log_lines(self):
        log = "\n".join([
            'time="2026-11-04T19:58:32.698767200+03:00" level=info msg="[TCP] 172.19.0.1:64428(Discord.exe) --> gateway.discord.gg:443 match ProcessName(Discord.exe) using socks-1309"',
            'time="2026-11-04T19:58:33.100000000+03:00" level=info msg="[UDP] 172.19.0.1:50000(Discord.exe) --> 66.22.196.3:50001 match ProcessName(Discord.exe) using socks-1309"',
            'time="2026-11-04T19:58:34.000000000+03:00" level=info msg="[TCP] 172.19.0.1:5000(chrome.exe) --> example.com:443 match Match using out"',
            'time="2026-11-04T19:58:35.000000000+03:00" level=info msg="[TCP] 172.19.0.1:5001(Telegram.exe) --> x:443 match ProcessName(Telegram.exe) using socks-1015"',
        ])
        rep = A.parse_traffic(log, "socks-1309")
        self.assertEqual((rep.tcp, rep.udp), (1, 1))
        self.assertEqual(rep.recent[1], "19:58:33 [UDP] Discord.exe -> 66.22.196.3:50001")

    def test_without_egress_autodetects(self):
        cfg = A.build_tun_config([A.AppRule(["Discord.exe"], 1309)], "")
        self.assertTrue(cfg["tun"]["auto-detect-interface"])
        self.assertNotIn("interface-name", [p for p in cfg["proxies"] if p["name"] == "out"][0])

    def test_mihomo_accepts_config(self):
        from vless2socks.amneziawg import find_mihomo
        exe = find_mihomo()
        if not exe:
            self.skipTest("mihomo не установлен")
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "c.yaml"
            conf.write_text(json.dumps(A.build_tun_config([A.AppRule(["Discord.exe"], 1309)], "x")), encoding="utf-8")
            r = subprocess.run([str(exe), "-t", "-d", tmp, "-f", str(conf)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", creationflags=0x08000000)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.m = A.AppTunManager(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, state, age=0.0, msg=""):
        (Path(self.tmp.name) / "status.json").write_text(json.dumps(
            {"state": state, "msg": msg, "pid": 1, "ts": (time.time() - age) * 1000}), encoding="utf-8")

    def test_no_file_is_stopped(self):
        self.assertEqual(self.m.status().state, "stopped")

    def test_fresh_heartbeat_running_stale_stopped(self):
        self._write("running")
        self.assertTrue(self.m.status().running)
        self._write("running", age=30)
        self.assertEqual(self.m.status().state, "stopped")

    def test_stale_starting_is_stopped(self):
        """A helper killed while starting left "starting" for good: every later start waited for it (11.11.2026)."""
        self._write("starting", msg="mihomo поднимает адаптер")
        self.assertEqual(self.m.status().state, "starting")
        self._write("starting", age=A.STARTING_STALE + 5, msg="mihomo поднимает адаптер")
        self.assertEqual(self.m.status().state, "stopped")
        self.m._starting_since = time.time()              # a new start of ours: "starting" until a fresh status
        self.assertEqual(self.m.status().state, "starting")

    def test_starting_until_fresh_status(self):
        self._write("stopped", age=60, msg="old")
        self.m._starting_since = time.time()
        self.assertEqual(self.m.status().state, "starting")
        self._write("stopped", msg="Access is denied")
        st = self.m.status()
        self.assertEqual((st.state, st.msg), ("stopped", "Access is denied"))

    def test_stop_writes_stop_file(self):
        self._write("running")
        with mock.patch.object(A.time, "sleep"):
            self.m.stop(wait=0.01)
        self.assertTrue((Path(self.tmp.name) / "stop").exists())

    def test_start_requires_apps(self):
        with self.assertRaises(A.AppTunError):
            self.m.start([A.AppRule([], 1309)])

    def test_uac_declined(self):
        if sys.platform != "win32":
            self.skipTest("Windows only")
        with mock.patch("vless2socks.amneziawg.ensure_mihomo", return_value=Path("mihomo.exe")), \
             mock.patch.object(A, "choose_egress", return_value="eth"), \
             mock.patch.object(A.ctypes.windll.shell32, "ShellExecuteW", return_value=5):
            with self.assertRaises(A.AppTunError) as ctx:
                self.m.start([A.AppRule(["Discord.exe"], 1309)])
        self.assertIn("UAC", str(ctx.exception))


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class HelperTest(unittest.TestCase):
    """Помощник без прав администратора: TUN не создать - он должен сказать почему и не оставить mihomo."""

    def test_unelevated_helper_reports_and_cleans_up(self):
        from vless2socks.amneziawg import find_mihomo
        exe = find_mihomo()
        if not exe:
            self.skipTest("mihomo не установлен")
        import ctypes
        if ctypes.windll.shell32.IsUserAnAdmin():
            self.skipTest("под администратором TUN создастся по-настоящему")
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "config.yaml").write_text(json.dumps(A.build_tun_config([A.AppRule(["NoSuchApp.exe"], 1)], "")), encoding="utf-8")
            helper = d / "helper.ps1"
            helper.write_text(A.HELPER_PS1, encoding="utf-8-sig")
            p = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(helper),
                                "-Exe", str(exe), "-Dir", str(d), "-ParentPid", str(os.getpid()), "-Egress", ""],
                               capture_output=True, timeout=90, creationflags=0x08000000)
            self.assertEqual(p.returncode, 0, p.stderr.decode("cp866", "replace"))
            st = A.AppTunManager(d).status()
            self.assertEqual(st.state, "stopped")
            self.assertIn("denied", st.msg.lower())


class FallbackGroupTest(unittest.TestCase):
    """Мод "Приложения": у группы приложения несколько прокси - группа fallback "app-<group>" по порядку."""

    def test_several_ports_make_fallback_group(self):
        rule = A.AppRule(["Discord.exe", "Update"], ports=[1309, 1015, 1310], group="discord1", label="Приложение1")
        self.assertEqual(rule.port, 1309)
        self.assertEqual(rule.target, "app-discord1")
        cfg = A.build_tun_config([rule, A.AppRule(["Telegram.exe"], 1015)], "eth")
        self.assertEqual(cfg["rules"], [
            "PROCESS-NAME,Discord.exe,app-discord1",
            "PROCESS-NAME,Update.exe,app-discord1",
            "PROCESS-NAME,Telegram.exe,socks-1015",
            "MATCH,out",
        ])
        self.assertEqual(cfg["proxy-groups"], [{
            "name": "app-discord1", "type": "fallback", "proxies": ["socks-1309", "socks-1015", "socks-1310"],
            "url": A.FALLBACK_URL, "interval": A.FALLBACK_INTERVAL, "lazy": False}])
        # прокси одного порта - один на весь конфиг, даже если он и в группе, и в отдельном правиле
        names = [p["name"] for p in cfg["proxies"]]
        self.assertEqual(names, ["socks-1309", "socks-1015", "socks-1310", "out"])
        group_names = {g["name"] for g in cfg["proxy-groups"]}
        for line in cfg["rules"]:
            target = line.rsplit(",", 1)[1]
            self.assertTrue(target in names or target in group_names, line)

    def test_two_groups(self):
        cfg = A.build_tun_config([A.AppRule(["a.exe"], ports=[1, 2], group="a1"),
                                  A.AppRule(["b.exe"], ports=[2, 3], group="b1")])
        self.assertEqual([g["name"] for g in cfg["proxy-groups"]], ["app-a1", "app-b1"])
        self.assertEqual(cfg["proxy-groups"][1]["proxies"], ["socks-2", "socks-3"])
        self.assertEqual([p["name"] for p in cfg["proxies"]], ["socks-1", "socks-2", "socks-3", "out"])

    def test_one_port_as_before(self):
        for rule in (A.AppRule(["Discord.exe"], 1309), A.AppRule(["Discord.exe"], ports=[1309], group="discord1")):
            self.assertEqual(rule.ports, [1309])
            self.assertEqual(rule.target, "socks-1309")
            cfg = A.build_tun_config([rule], "")
            self.assertNotIn("proxy-groups", cfg)
            self.assertEqual(cfg["rules"], ["PROCESS-NAME,Discord.exe,socks-1309", "MATCH,out"])

    def test_mihomo_accepts_group_config(self):
        from vless2socks.amneziawg import find_mihomo
        exe = find_mihomo()
        if not exe:
            self.skipTest("mihomo не установлен")
        rules = [A.AppRule(["Discord.exe"], ports=[1309, 1015], group="discord1"), A.AppRule(["Telegram.exe"], 1310)]
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "c.yaml"
            conf.write_text(json.dumps(A.build_tun_config(rules, "x")), encoding="utf-8")
            r = subprocess.run([str(exe), "-t", "-d", tmp, "-f", str(conf)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", creationflags=0x08000000)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_traffic_by_group_name(self):
        log = "\n".join([
            'time="2026-11-06T10:00:01.000000000+03:00" level=info msg="[TCP] 172.19.0.1:1(Discord.exe) --> gateway.discord.gg:443 match ProcessName(Discord.exe) using app-discord1[socks-1309]"',
            'time="2026-11-06T10:00:02.000000000+03:00" level=info msg="[UDP] 172.19.0.1:2(Discord.exe) --> 66.22.196.3:50001 match ProcessName(Discord.exe) using app-discord1[socks-1015]"',
            'time="2026-11-06T10:00:03.000000000+03:00" level=info msg="[TCP] 172.19.0.1:3(Discord.exe) --> x:443 match ProcessName(Discord.exe) using app-discord10[socks-1310]"',
            'time="2026-11-06T10:00:04.000000000+03:00" level=info msg="[TCP] 172.19.0.1:4(chrome.exe) --> y:443 match Match using out"',
        ])
        rep = A.parse_traffic(log, "app-discord1")
        self.assertEqual((rep.tcp, rep.udp, rep.other), (1, 1, 1))   # app-discord10 - чужая группа
        self.assertEqual(rep.recent[1], "10:00:02 [UDP] Discord.exe -> 66.22.196.3:50001")
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "mihomo.log").write_text(log, encoding="utf-8")
            rep = A.AppTunManager(Path(tmp)).traffic_report(1309, name="app-discord1")
        self.assertEqual(rep.total, 2)


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class TaskModeTest(unittest.TestCase):
    """AppTunManager(use_task=True): подъём через задачу планировщика. Настоящие schtasks и UAC не вызываются."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp2 = tempfile.TemporaryDirectory()
        self.base, self.inbox = Path(self.tmp.name), Path(self.tmp2.name) / "in"
        self.m = A.AppTunManager(base_dir=self.base, use_task=True, in_dir=self.inbox)
        self.rules = [A.AppRule(["Discord.exe"], ports=[1309, 1015], group="discord1")]

    def tearDown(self):
        self.tmp.cleanup()
        self.tmp2.cleanup()

    def _patches(self, state="ok", rc=0):
        return (mock.patch.object(A, "task_state", return_value=state),
                mock.patch.object(A, "_schtasks", return_value=rc),
                mock.patch.object(A, "choose_egress", return_value="eth"))

    def test_dirs(self):
        self.assertTrue(self.m.use_task)
        self.assertEqual((self.m.dir, self.m.in_dir), (self.base, self.inbox))

    def test_stop_writes_to_in_dir(self):
        (self.base / "status.json").write_text(json.dumps(
            {"state": "running", "msg": "", "pid": 1, "ts": time.time() * 1000}), encoding="utf-8")
        with mock.patch.object(A.time, "sleep"):
            self.m.stop(wait=0.01)
        self.assertEqual((self.inbox / "stop").read_text(encoding="utf-8"), "stop")
        self.assertFalse((self.base / "stop").exists())   # в защищённую папку пользователь не пишет

    def test_start_without_task_refused(self):
        for state, word in (("missing", "не установлена"), ("outdated", "устарела")):
            ts, sch, eg = self._patches(state)
            with ts, sch as run, eg:
                with self.assertRaises(A.AppTunError) as ctx:
                    self.m.start(self.rules)
                run.assert_not_called()
            self.assertIn(word, str(ctx.exception))
            self.assertFalse((self.inbox / "config.yaml").exists())

    def test_old_mihomo_still_starts_through_the_task(self):
        ts, sch, eg = self._patches("mihomo_old")
        with ts, sch as run, eg:
            self.m.start(self.rules)
        run.assert_called_once_with("/Run", "/TN", A.TASK_NAME)
        self.assertTrue((self.inbox / "config.yaml").exists())

    def test_start_writes_request_and_runs_task(self):
        self.inbox.mkdir(parents=True)
        (self.inbox / "stop").write_text("stop", encoding="utf-8")   # старый stop не должен погасить новый запуск
        ts, sch, eg = self._patches("ok")
        with ts, sch as run, eg:
            self.m.start(self.rules)
        run.assert_called_once_with("/Run", "/TN", A.TASK_NAME)
        cfg = json.loads((self.inbox / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["rules"][0], "PROCESS-NAME,Discord.exe,app-discord1")
        self.assertEqual(cfg["proxy-groups"][0]["proxies"], ["socks-1309", "socks-1015"])
        self.assertEqual([p for p in cfg["proxies"] if p["name"] == "out"][0]["interface-name"], "eth")
        req = json.loads((self.inbox / "request.json").read_text(encoding="utf-8"))
        self.assertEqual(req, {"pid": os.getpid(), "egress": "eth"})
        self.assertFalse((self.inbox / "stop").exists())
        self.assertFalse((self.base / "config.yaml").exists())
        self.assertEqual(self.m.status().state, "starting")
        self.assertEqual(self.m.rules, self.rules)

    def test_schtasks_run_failed(self):
        ts, sch, eg = self._patches("ok", rc=1)
        with ts, sch, eg:
            with self.assertRaises(A.AppTunError):
                self.m.start(self.rules)
        self.assertEqual(self.m._starting_since, 0.0)
        self.assertEqual(self.m.status().state, "stopped")


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class TaskStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.sd = mock.patch.object(A, "secure_dir", return_value=self.d)
        self.sd.start()

    def tearDown(self):
        self.sd.stop()
        self.tmp.cleanup()

    def _no_own_mihomo(self):
        patcher = mock.patch("vless2socks.amneziawg.find_mihomo", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _install(self, task=A.TASK_PS1, helper=A.HELPER_PS1):
        self._no_own_mihomo()
        # так же, как _run_setup: текстовый режим (CRLF) и BOM
        (self.d / "task.ps1").write_text(task, encoding="utf-8-sig")
        (self.d / "helper.ps1").write_text(helper, encoding="utf-8-sig")
        (self.d / "mihomo.exe").write_bytes(b"MZ")

    def test_missing_without_files(self):
        with mock.patch.object(A, "_schtasks", return_value=0) as run:
            self.assertEqual(A.task_state(), "missing")
        run.assert_not_called()

    def test_missing_without_task(self):
        self._install()
        with mock.patch.object(A, "_schtasks", return_value=1) as run:
            self.assertEqual(A.task_state(), "missing")
        run.assert_called_once_with("/Query", "/TN", A.TASK_NAME)

    def test_outdated_scripts(self):
        self._install(helper=A.HELPER_PS1 + "# старая версия\n")
        with mock.patch.object(A, "_schtasks", return_value=0):
            self.assertEqual(A.task_state(), "outdated")
        self._install(task="# old\n")
        with mock.patch.object(A, "_schtasks", return_value=0):
            self.assertEqual(A.task_state(), "outdated")

    def test_ok_when_same(self):
        self._install()
        with mock.patch.object(A, "_schtasks", return_value=0):
            self.assertEqual(A.task_state(), "ok")

    def test_mihomo_of_the_program_is_compared(self):
        self._install()
        own = self.d / "own_mihomo.exe"
        with mock.patch.object(A, "_schtasks", return_value=0), \
                mock.patch("vless2socks.amneziawg.find_mihomo", return_value=own):
            own.write_bytes(b"MZ")
            self.assertEqual(A.task_state(), "ok")
            own.write_bytes(b"MY")                               # same size, another build
            self.assertEqual(A.task_state(), "mihomo_old")       # the old copy works on: no UAC, the window offers

    def test_other_scripts_win_over_other_mihomo(self):
        self._install(helper=A.HELPER_PS1 + "# старая версия\n")
        own = self.d / "own_mihomo.exe"
        own.write_bytes(b"MY")
        with mock.patch.object(A, "_schtasks", return_value=0), \
                mock.patch("vless2socks.amneziawg.find_mihomo", return_value=own):
            self.assertEqual(A.task_state(), "outdated")

    def test_mihomo_that_cannot_be_compared_keeps_the_task(self):
        self._install()
        with mock.patch.object(A, "_schtasks", return_value=0), \
                mock.patch.object(A, "_same_mihomo", side_effect=OSError("busy")):
            self.assertEqual(A.task_state(), "mihomo_old")

    def test_usable_states(self):
        self.assertEqual(set(A.TASK_USABLE), {"ok", "mihomo_old"})


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class SetupOrderTest(unittest.TestCase):
    """SETUP_PS1: the busy mihomo.exe goes first, so a failed copy leaves the old scripts with the old exe. Only the copy
    lines of the script run here (temp folders, a file held open): no UAC, no task, no ProgramData."""

    HARNESS = """param([string]$Src, [string]$d, [string]$Result, [switch]$Busy)
$ErrorActionPreference = 'Stop'
$lock = $null
if ($Busy) { $lock = [IO.File]::Open((Join-Path $d 'mihomo.exe'), 'Open', 'Read', 'None') }
try {
%s
    'ok' | Set-Content -Encoding UTF8 $Result
} catch {
    ('error: ' + $_.Exception.Message) | Set-Content -Encoding UTF8 $Result
} finally {
    if ($lock) { $lock.Close() }
}
"""

    def copy_lines(self):
        lines = A.SETUP_PS1.splitlines()
        hits = [i for i, x in enumerate(lines) if "Copy-Item" in x]
        return "\n".join(lines[hits[0]:hits[-1] + 1])

    def run_copy(self, busy):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            src.mkdir()
            dst.mkdir()
            for name in ("mihomo.exe", "helper.ps1", "task.ps1"):
                (src / name).write_text("new", encoding="utf-8")
                (dst / name).write_text("old", encoding="utf-8")
            script, result = Path(tmp) / "copy.ps1", Path(tmp) / "result.txt"
            script.write_text(self.HARNESS % self.copy_lines(), encoding="utf-8-sig")
            args = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                    "-Src", str(src), "-d", str(dst), "-Result", str(result)] + (["-Busy"] if busy else [])
            subprocess.run(args, capture_output=True, timeout=60, creationflags=0x08000000)
            return (result.read_text(encoding="utf-8-sig").strip(),
                    {n: (dst / n).read_text(encoding="utf-8") for n in ("mihomo.exe", "helper.ps1", "task.ps1")})

    def test_mihomo_is_copied_before_the_scripts(self):
        self.assertLess(A.SETUP_PS1.index("'mihomo.exe') -ErrorAction Stop"), A.SETUP_PS1.index("'helper.ps1', 'task.ps1'"))
        self.assertNotIn("'task.ps1', 'mihomo.exe'", A.SETUP_PS1)

    def test_busy_exe_leaves_the_old_scripts(self):
        text, files = self.run_copy(busy=True)
        self.assertTrue(text.startswith("error: не удалось заменить mihomo.exe"), text)
        self.assertIn("TUN ещё работает", text)
        self.assertEqual(set(files.values()), {"old"})

    def test_free_exe_replaces_everything(self):
        text, files = self.run_copy(busy=False)
        self.assertEqual(text, "ok")
        self.assertEqual(set(files.values()), {"new"})

    def test_error_of_the_script_reaches_the_user_without_its_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "m.exe"
            exe.write_bytes(b"MZ")

            def uac(*args):
                (Path(tmp) / "runtime" / "app-tun-setup" / "result.txt").write_text("error: занято", encoding="utf-8-sig")
                return 42
            shell = mock.Mock()
            shell.windll.shell32.ShellExecuteW.side_effect = uac
            with mock.patch.object(A, "ctypes", shell), mock.patch.object(A, "APP_DIR", Path(tmp)), \
                    mock.patch("vless2socks.amneziawg.ensure_mihomo", return_value=exe):
                with self.assertRaises(A.AppTunError) as ctx:
                    A.install_task()
        self.assertEqual(str(ctx.exception), "занято")


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class PowerShellSyntaxTest(unittest.TestCase):
    """Скрипты задачи разбираются парсером PowerShell без выполнения: синтаксических ошибок 0."""

    PARSE = ("$ErrorActionPreference = 'Stop'; "
             "foreach ($p in ($env:V2S_PS_FILES -split '\\|')) { "
             "$t = [IO.File]::ReadAllText($p); $tk = $null; $e = $null; "
             "[void][System.Management.Automation.Language.Parser]::ParseInput($t, [ref]$tk, [ref]$e); "
             "Write-Output ('{0}={1}' -f [IO.Path]::GetFileName($p), $e.Count); "
             "foreach ($x in $e) { Write-Output ('  ' + $x.Extent.StartLineNumber + ': ' + $x.Message) } }")

    def test_scripts_parse(self):
        scripts = {"task.ps1": A.TASK_PS1, "setup.ps1": A.SETUP_PS1, "helper.ps1": A.HELPER_PS1}
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, text in scripts.items():
                path = Path(tmp) / name
                path.write_text(text, encoding="utf-8-sig")
                paths.append(str(path))
            env = dict(os.environ, V2S_PS_FILES="|".join(paths))
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", self.PARSE],
                               capture_output=True, timeout=60, env=env, creationflags=0x08000000)
        out = r.stdout.decode("utf-8", "replace") + r.stderr.decode("cp866", "replace")
        self.assertEqual(r.returncode, 0, out)
        for name in scripts:
            self.assertIn(f"{name}=0", out, out)


WIFI = A.NetIf("Беспроводная сеть", "RZ616 Wi-Fi 6E 160MHz", type=71, hardware=True, up=True)
ETH = A.NetIf("Ethernet", "Realtek PCIe GbE", type=6, hardware=True, up=True)
HAPP = A.NetIf("happ-xray", "Happ Tunnel", type=53, up=True)
THRONE = A.NetIf("throne-tun", "sing-tun Tunnel", type=53, up=True)
OURS = A.NetIf(A.TUN_NAME, "Meta Tunnel", type=53, up=True)
OTHER_VPN = A.NetIf("OpenVPN TAP-Windows6", "TAP-Windows Adapter V9", type=53, up=True)


def down(nif):
    return A.NetIf(nif.alias, nif.desc, nif.type, nif.hardware, up=False)


class EgressTest(unittest.TestCase):
    """Выход app-TUN (LeakGuard SPEC §11 п.10): никогда не физический адаптер, пока работает VPN-клиент из
    реестра VPN_CLIENTS; поднят TUN клиента - выход через него по приоритету."""

    def choose(self, ifs, procs=(), prev="Беспроводная сеть", clients=None):
        return A.choose_egress(previous=lambda: prev, ifs=ifs, procs=set(procs),
                               clients=A.vpn_clients([]) if clients is None else clients)

    def test_physical_detection(self):
        self.assertTrue(WIFI.physical and ETH.physical)
        for nif in (HAPP, THRONE, OURS, OTHER_VPN, A.NetIf("vEthernet (WSL)", "Hyper-V Virtual Ethernet Adapter", 6)):
            self.assertFalse(nif.physical, nif)

    def test_registry_happ_first_then_throne(self):
        clients = A.vpn_clients([])
        self.assertEqual([c.name for c in clients][:2], ["Happ", "Throne"])
        self.assertTrue(clients[0].owns(HAPP) and clients[1].owns(THRONE))
        self.assertFalse(clients[0].owns(OURS) or clients[1].owns(OURS))

    def test_happ_tun_is_the_egress(self):
        self.assertEqual(self.choose([WIFI, OURS, HAPP], ["happ.exe"]), "happ-xray")

    def test_throne_tun_is_the_egress(self):
        self.assertEqual(self.choose([WIFI, THRONE], ["throne.exe", "thronecore.exe"]), "throne-tun")

    def test_both_up_priority_wins(self):
        self.assertEqual(self.choose([WIFI, THRONE, HAPP]), "happ-xray")
        clients = A.vpn_clients([{"name": "Throne", "processes": ["Throne.exe"], "interfaces": ["throne-tun"],
                                  "priority": 1}])
        self.assertEqual(self.choose([WIFI, HAPP, THRONE], clients=clients), "throne-tun")

    def test_none_running_physical_is_fine(self):
        self.assertEqual(self.choose([WIFI, ETH], ["chrome.exe"]), "Беспроводная сеть")
        self.assertEqual(self.choose([WIFI], prev=""), "")                  # no VPN: auto-detect as before

    def test_client_running_without_tun_refuses_physical(self):
        for procs, ifs, who in ((["happ.exe"], [WIFI], "Happ"), (["thronecore.exe"], [WIFI], "Throne"),
                                ([], [WIFI, down(HAPP)], "Happ")):
            with self.assertRaises(A.EgressUnsafe) as ctx:
                self.choose(ifs, procs)
            self.assertIn(who, str(ctx.exception))
        with self.assertRaises(A.EgressUnsafe):
            self.choose([WIFI], ["happ.exe"], prev="")                     # auto-detect would pick Wi-Fi too

    def test_client_running_other_vpn_egress_allowed(self):
        self.assertEqual(self.choose([WIFI, OTHER_VPN], ["happ.exe"], prev="OpenVPN TAP-Windows6"),
                         "OpenVPN TAP-Windows6")

    def test_settings_add_a_client(self):
        wg = A.NetIf("wg-home", "WireGuard Tunnel", type=53, up=True)
        clients = A.vpn_clients([{"name": "WireGuard", "processes": "wireguard.exe", "interfaces": ["wg-home"],
                                  "priority": 30}, {"bad": 1}, "x", {"name": "Bad", "priority": "high"}])
        self.assertEqual([c.name for c in clients], ["Happ", "Throne", "WireGuard"])
        self.assertEqual(self.choose([WIFI, wg], clients=clients), "wg-home")
        with self.assertRaises(A.EgressUnsafe):
            self.choose([WIFI], ["wireguard.exe"], clients=clients)

    def test_egress_problem(self):
        c = A.vpn_clients([])
        self.assertEqual(A.egress_problem("happ-xray", [WIFI, HAPP, OURS], set(), c), "")
        self.assertIn("happ-xray", A.egress_problem("Беспроводная сеть", [WIFI, HAPP, OURS], set(), c))
        self.assertIn("happ-xray", A.egress_problem("throne-tun", [WIFI, HAPP, THRONE], set(), c))
        self.assertIn("throne-tun", A.egress_problem("", [WIFI, THRONE], set(), c))
        self.assertIn("Happ", A.egress_problem("Беспроводная сеть", [WIFI], {"happ.exe"}, c))
        self.assertEqual(A.egress_problem("Беспроводная сеть", [WIFI], {"explorer.exe"}, c), "")

    def test_manager_unknown_egress_not_checked(self):
        m = A.AppTunManager(base_dir=Path(tempfile.gettempdir()) / "v2s-egress-test")
        with mock.patch.object(A, "egress_problem", return_value="x") as ep:
            self.assertEqual(m.egress_problem(), "")                       # not started by this process
            m.rules, m.egress = [A.AppRule(["Discord.exe"], 1309)], "Беспроводная сеть"
            self.assertEqual(m.egress_problem(), "x")
        ep.assert_called_once_with("Беспроводная сеть")

    def test_start_refused_writes_nothing(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        inbox = Path(tmp.name) / "in"
        m = A.AppTunManager(base_dir=Path(tmp.name), use_task=True, in_dir=inbox)
        with mock.patch.object(A, "task_state", return_value="ok"), \
             mock.patch.object(A, "_schtasks", return_value=0) as run, \
             mock.patch.object(A, "list_interfaces", return_value=[WIFI]), \
             mock.patch.object(A, "process_names", return_value={"happ.exe"}), \
             mock.patch.object(A, "vpn_clients", return_value=A.vpn_clients([])), \
             mock.patch.object(A, "previous_egress", return_value="Беспроводная сеть"):
            with self.assertRaises(A.EgressUnsafe):
                m.start([A.AppRule(["Discord.exe"], 1309)])
        run.assert_not_called()
        self.assertFalse((inbox / "request.json").exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_native_readers(self):
        ifs = A.list_interfaces()
        self.assertTrue(ifs and all(isinstance(i.alias, str) and i.alias for i in ifs))
        self.assertTrue(any(i.type == 24 and i.up for i in ifs))              # IF_TYPE_SOFTWARE_LOOPBACK
        self.assertIn(Path(sys.executable).name.lower(), A.process_names())


if __name__ == "__main__":
    unittest.main()
