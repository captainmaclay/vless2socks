"""TUN для приложений (vless2socks/app_tun.py): правила, конфиг mihomo, статус, помощник."""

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
             mock.patch.object(A, "previous_egress", return_value="eth"), \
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


class OverviewContextMenuTest(unittest.TestCase):
    """ПКМ по карточке в «Обзоре» -> «Приложения через TUN» (без открытой вкладки прокси)."""

    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except Exception:
            self.skipTest("Tkinter display not available")
        for name in ("save_all", "refresh_current_page_tabs", "refresh_overview", "update_tray_icon"):
            setattr(self.root, name, lambda *a, **k: None)
        self.root.instances = []

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def _labels(self, menu):
        return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
                if menu.type(i) != "separator"]

    def test_submenu_off_and_on(self):
        import tkinter as tk
        import gui
        inst = gui.ProxyInstance(self.root, {"url": "", "listen": "127.0.0.1:1309", "appTun": "Discord"}, 0)
        self.root.instances = [inst]
        self.assertEqual(inst.app_tun_apps(), ["Discord.exe"])  # вкладка не построена - из cfg
        parent = tk.Menu(self.root)

        with mock.patch.object(A.AppTunManager, "status", return_value=A.TunStatus("stopped")):
            sub = gui.VlessApp._app_tun_submenu(self.root, parent, inst)
            labels = self._labels(sub)
            self.assertIn("Discord.exe", labels[0])
            self.assertIn(gui.t("btn_app_tun_on"), labels)
            with mock.patch.object(inst, "toggle_app_tun") as toggle:
                sub.invoke(labels.index(gui.t("btn_app_tun_on")) + 1)  # +1: separator after the header
                toggle.assert_called_once()

        mgr = A.manager()
        mgr.rules = [A.AppRule(["Discord.exe"], 1309)]
        try:
            with mock.patch.object(A.AppTunManager, "status", return_value=A.TunStatus("running")):
                self.assertEqual(inst.app_tun_state(), "running")
                labels = self._labels(gui.VlessApp._app_tun_submenu(self.root, parent, inst))
                self.assertIn(gui.t("btn_app_tun_off"), labels)
                self.assertTrue(labels[0].startswith(gui.t("ctx_app_tun_on")))
        finally:
            mgr.rules = []

    def test_edit_programs_saves_cfg(self):
        import gui
        inst = gui.ProxyInstance(self.root, {"url": "", "listen": "127.0.0.1:1309"}, 0)
        self.assertEqual(inst.set_app_tun_apps("discord, Telegram.exe"), ["discord.exe", "Telegram.exe"])
        self.assertEqual(inst.cfg["appTun"], "discord.exe, Telegram.exe")


if __name__ == "__main__":
    unittest.main()
