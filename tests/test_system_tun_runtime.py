"""Системный TUN (vless2socks/system_tun.py): конфиг mihomo, файл для LeakGuard, статус по status.json.
Только моки: настоящий TUN, UAC (runas) и mihomo не запускаются."""

import ipaddress
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from vless2socks import system_tun as S

XRAY = r"C:\proj\vless2socks\bin\xray.exe"
MIHOMO = r"C:\proj\vless2socks\bin\mihomo.exe"


def _cfg(**kw):
    kw.setdefault("socks_port", 1888)
    kw.setdefault("egress", "Wi-Fi")
    return S.build_config(S.SystemTunSpec(**kw))


class BuildConfigTest(unittest.TestCase):
    def test_main_proxy_port_and_tun_name(self):
        cfg = _cfg(socks_port=1999, tun_name="v2s-test")
        main = [p for p in cfg["proxies"] if p["type"] == "socks5"]
        self.assertEqual(main, [{"name": S.MAIN_PROXY, "type": "socks5", "server": "127.0.0.1",
                                 "port": 1999, "udp": True}])
        self.assertEqual(cfg["tun"]["device"], "v2s-test")
        self.assertEqual(_cfg()["tun"]["device"], "v2s-system")
        self.assertEqual(cfg["rules"][-1], f"MATCH,{S.MAIN_PROXY}")

    def test_bad_port(self):
        for port in (0, -1, 70000):
            with self.assertRaises(ValueError):
                _cfg(socks_port=port)

    def test_whole_ipv4_routed(self):
        tun = _cfg()["tun"]
        self.assertTrue(tun["enable"] and tun["auto-route"])
        nets = [ipaddress.ip_network(r) for r in tun["route-address"]]
        self.assertEqual(sum(n.num_addresses for n in nets), 2 ** 32)
        # TUN для приложений (четыре /2) уже - при совместной работе выигрывает свои программы
        self.assertTrue(all(n.prefixlen == 1 for n in nets))
        self.assertIn("192.168.0.0/16", tun["route-exclude-address"])
        self.assertFalse(tun["strict-route"])
        self.assertEqual(tun["mtu"], 1500)
        self.assertEqual(S.TUN_MTU, 1500)
        # its own address (mihomo takes it from dns.fake-ip-range): the default 198.18.0.1/30 belongs to v2s-apps
        self.assertEqual(_cfg()["dns"]["fake-ip-range"], "198.19.0.1/16")

    def test_lan_direct_before_match(self):
        rules = _cfg()["rules"]
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"):
            self.assertIn(f"IP-CIDR,{net},{S.DIRECT_PROXY},no-resolve", rules)
        self.assertTrue(all(r.startswith(("IP-CIDR", "PROCESS-PATH")) for r in rules[:-1]))

    def test_direct_programs_by_full_path(self):
        rules = _cfg(direct_programs=[XRAY, f'"{MIHOMO}"', XRAY.upper(), "xray.exe", r"C:\a,b\x.exe", ""])["rules"]
        pp = [r for r in rules if r.startswith("PROCESS-PATH")]
        self.assertEqual(pp, [f"PROCESS-PATH,{XRAY},{S.DIRECT_PROXY}", f"PROCESS-PATH,{MIHOMO},{S.DIRECT_PROXY}"])
        self.assertFalse(any("PROCESS-NAME" in r for r in rules))  # имя совпало бы с чужими xray (Happ)

    def test_direct_via_physical_egress(self):
        cfg = _cfg(egress="Ethernet 2")
        direct = next(p for p in cfg["proxies"] if p["name"] == S.DIRECT_PROXY)
        self.assertEqual(direct["type"], "direct")
        self.assertEqual(direct["interface-name"], "Ethernet 2")
        self.assertFalse(cfg["tun"]["auto-detect-interface"])
        auto = _cfg(egress="")
        self.assertNotIn("interface-name", next(p for p in auto["proxies"] if p["name"] == S.DIRECT_PROXY))
        self.assertTrue(auto["tun"]["auto-detect-interface"])

    def test_only_two_proxies(self):
        self.assertEqual({p["name"] for p in _cfg()["proxies"]}, {S.MAIN_PROXY, S.DIRECT_PROXY})

    def test_dns_hijack_without_fake_ip(self):
        cfg = _cfg(direct_domains=["kz2.un1.pro", "1.2.3.4", "KZ2.un1.pro.", "bad,dom"])
        self.assertIn("any:53", cfg["tun"]["dns-hijack"])
        dns = cfg["dns"]
        self.assertTrue(dns["enable"])
        self.assertEqual(dns["enhanced-mode"], "redir-host")
        self.assertTrue(all(ns.endswith(f"#{S.MAIN_PROXY}") for ns in dns["nameserver"]))
        self.assertEqual(list(dns["nameserver-policy"]), ["+.kz2.un1.pro"])
        self.assertTrue(all(ns.endswith(f"#{S.DIRECT_PROXY}") for ns in dns["nameserver-policy"]["+.kz2.un1.pro"]))
        self.assertNotIn("nameserver-policy", _cfg()["dns"])

    def test_pure(self):
        spec = S.SystemTunSpec(1888, direct_programs=[XRAY], egress="Wi-Fi")
        self.assertEqual(S.build_config(spec), S.build_config(spec))
        self.assertEqual(spec.direct_programs, [XRAY])
        json.dumps(S.build_config(spec))  # пишется в config.yaml как JSON

    def test_direct_hosts_go_to_hosts(self):
        cfg = _cfg(direct_hosts={"kz2.un1.pro": ["1.2.3.4"], "de1.un1.pro": ["5.6.7.8", "5.6.7.9"]})
        self.assertEqual(cfg["hosts"], {"de1.un1.pro": ["5.6.7.8", "5.6.7.9"], "kz2.un1.pro": ["1.2.3.4"]})
        self.assertTrue(cfg["dns"]["use-hosts"])
        self.assertNotIn("hosts", cfg["dns"])  # раздел верхнего уровня, не внутри dns
        json.dumps(cfg)

    def test_name_with_hosts_not_in_nameserver_policy(self):
        cfg = _cfg(direct_domains=["kz2.un1.pro", "de1.un1.pro"], direct_hosts={"KZ2.un1.pro.": ["1.2.3.4"]})
        self.assertEqual(list(cfg["hosts"]), ["kz2.un1.pro"])
        self.assertEqual(list(cfg["dns"]["nameserver-policy"]), ["+.de1.un1.pro"])
        # все имена с адресами - политики нет совсем
        only = _cfg(direct_domains=["kz2.un1.pro"], direct_hosts={"kz2.un1.pro": ["1.2.3.4"]})
        self.assertNotIn("nameserver-policy", only["dns"])

    def test_name_without_addresses_stays_in_policy(self):
        cfg = _cfg(direct_domains=["kz2.un1.pro", "de1.un1.pro"],
                   direct_hosts={"kz2.un1.pro": [], "de1.un1.pro": ["мусор", "::1"]})
        self.assertNotIn("hosts", cfg)
        policy = cfg["dns"]["nameserver-policy"]
        self.assertEqual(list(policy), ["+.kz2.un1.pro", "+.de1.un1.pro"])
        self.assertTrue(all(ns.endswith(f"#{S.DIRECT_PROXY}") for v in policy.values() for ns in v))

    def test_hosts_normalized_and_junk_dropped(self):
        cfg = _cfg(direct_hosts={
            "KZ2.Un1.Pro.": ["10.0.0.9", "9.9.9.9", " 1.2.3.4 ", "1.2.3.4", "::1", "abc", "", None, 5, "1.2.3",
                             "0.0.0.0", "1.2.3.4.5", "2001:db8::1"],
            "kz2.un1.pro": ["8.8.4.4"],            # то же имя в другом регистре - адреса складываются
            "one.example": "7.7.7.7",              # одна строка вместо списка
            "5.6.7.8": ["1.1.1.1"],                # имя - IP-адрес
            "": ["1.1.1.1"],
            "bad,name": ["1.1.1.1"],
            "empty.example": [],
            "junk.example": ["nope", "::1", ""],
        })
        # по возрастанию как адреса, а не как строки: 9.9.9.9 раньше 10.0.0.9
        self.assertEqual(cfg["hosts"], {"kz2.un1.pro": ["1.2.3.4", "8.8.4.4", "9.9.9.9", "10.0.0.9"],
                                        "one.example": ["7.7.7.7"]})
        self.assertEqual(list(cfg["hosts"]), ["kz2.un1.pro", "one.example"])

    def test_no_hosts_key_without_direct_hosts(self):
        self.assertNotIn("hosts", _cfg())
        self.assertNotIn("hosts", _cfg(direct_hosts={}))
        self.assertNotIn("hosts", _cfg(direct_hosts=None))
        self.assertNotIn("hosts", _cfg(direct_hosts=["kz2.un1.pro"]))  # не словарь
        self.assertNotIn("hosts", _cfg(direct_hosts={"kz2.un1.pro": ["::1"]}))

    def test_controller_only_with_port_and_secret(self):
        cfg = _cfg(controller_port=19090, controller_secret="s3cr3t")
        self.assertEqual(cfg["external-controller"], "127.0.0.1:19090")  # только локальный адрес
        self.assertEqual(cfg["secret"], "s3cr3t")
        for kw in ({}, {"controller_port": 0, "controller_secret": "s3cr3t"},
                   {"controller_port": 19090, "controller_secret": ""},
                   {"controller_port": 19090, "controller_secret": "   "},
                   {"controller_port": -1, "controller_secret": "s3cr3t"},
                   {"controller_port": 70000, "controller_secret": "s3cr3t"}):
            bad = _cfg(**kw)
            self.assertNotIn("external-controller", bad, kw)
            self.assertNotIn("secret", bad, kw)
            self.assertNotIn("external-ui", bad, kw)


class LeakGuardStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "runtime" / "system_tun.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _state(self, **kw):
        st = {"enabled": True, "port": 1888, "tun_name": "v2s-system", "chain": "chain-7", "xray": XRAY,
              "current": {"sid": "Proxy-42", "host": "kz2.un1.pro", "ips": ["1.2.3.4"], "port": 443},
              "pool": [{"sid": "Proxy-42", "host": "kz2.un1.pro", "port": 443, "ips": ["1.2.3.4"]}]}
        st.update(kw)
        return st

    def test_format(self):
        S.write_leakguard_state(self._state(), self.path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["pool"][0]["ips"], ["1.2.3.4"])
        self.assertEqual(data["xray"], XRAY)
        self.assertRegex(data["updated"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertFalse(self.path.read_bytes().startswith(b"\xef\xbb\xbf"))  # без BOM
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_unchanged_not_rewritten_changed_rewritten(self):
        S.write_leakguard_state(self._state(updated="2026-11-16T15:00:00+03:00"), self.path)
        S.write_leakguard_state(self._state(updated="2026-11-16T16:00:00+03:00"), self.path)
        self.assertEqual(json.loads(self.path.read_text("utf-8"))["updated"], "2026-11-16T15:00:00+03:00")
        S.write_leakguard_state(self._state(updated="2026-11-16T16:00:00+03:00"), self.path, force=True)
        self.assertEqual(json.loads(self.path.read_text("utf-8"))["updated"], "2026-11-16T16:00:00+03:00")
        S.write_leakguard_state(self._state(current={"sid": "Proxy-9"}), self.path)
        self.assertEqual(json.loads(self.path.read_text("utf-8"))["current"], {"sid": "Proxy-9"})

    def test_retry_on_access_denied(self):
        real = os.replace
        calls = []

        def flaky(src, dst):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError(13, "Отказано в доступе", str(dst), 5)
            return real(src, dst)

        with mock.patch.object(S.os, "replace", flaky), mock.patch.object(S, "_REPLACE_PAUSE", 0):
            S.write_leakguard_state(self._state(), self.path)
        self.assertEqual(len(calls), 3)
        self.assertTrue(json.loads(self.path.read_text("utf-8"))["enabled"])
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_gives_up_and_keeps_old_file(self):
        S.write_leakguard_state(self._state(port=1), self.path)
        with mock.patch.object(S.os, "replace", side_effect=PermissionError(13, "denied")), \
                mock.patch.object(S, "_REPLACE_PAUSE", 0):
            with self.assertRaises(PermissionError):
                S.write_leakguard_state(self._state(port=2), self.path)
        self.assertEqual(json.loads(self.path.read_text("utf-8"))["port"], 1)  # старый файл цел
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_concurrent_writers_never_half_file(self):
        S.write_leakguard_state(self._state(port=0), self.path)
        stop = threading.Event()
        bad = []

        def reader():
            while not stop.is_set():
                try:
                    json.loads(self.path.read_text("utf-8"))
                except PermissionError:
                    pass
                except ValueError as exc:
                    bad.append(exc)

        t = threading.Thread(target=reader)
        t.start()
        try:
            for i in range(1, 60):
                S.write_leakguard_state(self._state(port=i), self.path)
        finally:
            stop.set()
            t.join()
        self.assertEqual(bad, [])
        self.assertEqual(json.loads(self.path.read_text("utf-8"))["port"], 59)

    def test_default_path(self):
        self.assertEqual(S.leakguard_state_path(Path("C:/x")), Path("C:/x/runtime/system_tun.json"))


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.m = S.SystemTunManager(base_dir=self.dir)
        (self.dir / "spec.json").write_text(json.dumps(
            {"socks_port": 1888, "tun_name": "v2s-system", "egress": "Wi-Fi", "started": 1700000000.0}), "utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _status(self, state, age=0.0, msg="", pid=0):
        (self.dir / "status.json").write_text(json.dumps(
            {"state": state, "msg": msg, "pid": pid, "ts": int((time.time() - age) * 1000)}), "utf-8-sig")

    def test_running(self):
        self._status("running", pid=4242)
        with mock.patch.object(S, "_socks_alive", return_value=True) as alive:
            st = self.m.status()
        alive.assert_called_once_with(1888)
        self.assertEqual({k: st[k] for k in ("running", "tun", "socks_port", "error", "since", "pid", "egress")},
                         {"running": True, "tun": "v2s-system", "socks_port": 1888, "error": "",
                          "since": 1700000000.0, "pid": 4242, "egress": "Wi-Fi"})
        self.assertTrue(st["socks_alive"])

    def test_stale_heartbeat(self):
        self._status("running", age=S.HEARTBEAT_STALE + 5)
        st = self.m.status()
        self.assertFalse(st["running"])
        self.assertIn("не отвечает", st["error"])
        self.assertEqual(st["since"], 0.0)

    def test_stopped_with_reason(self):
        self._status("stopped", msg="пропал интерфейс Wi-Fi")
        st = self.m.status()
        self.assertEqual((st["running"], st["state"], st["error"]), (False, "stopped", "пропал интерфейс Wi-Fi"))

    def test_no_files(self):
        st = S.SystemTunManager(base_dir=self.dir / "none").status()
        self.assertEqual((st["running"], st["socks_port"], st["tun"]), (False, 0, "v2s-system"))

    def test_waiting_for_uac_then_timeout(self):
        self.m._starting_since = time.time()
        self.assertEqual(self.m.status()["state"], "starting")
        self.m._starting_since = time.time() - S.START_WAIT - 1
        st = self.m.status()
        self.assertEqual(st["state"], "stopped")
        self.assertIn("UAC", st["error"])

    def test_stop_writes_stop_file_in_own_dir(self):
        self._status("running")
        with mock.patch.object(S, "_socks_alive", return_value=False):
            self.m.stop(wait=0)
        self.assertTrue((self.dir / "stop").exists())
        self.assertNotEqual(S.runtime_dir().name, "app-tun")

    def test_start_without_physical_egress_fails_without_runas(self):
        if os.name != "nt":
            self.skipTest("Windows")
        import vless2socks.amneziawg as awg
        with mock.patch.object(awg, "ensure_mihomo", return_value=Path(MIHOMO)), \
                mock.patch.object(awg, "physical_interface", return_value=""), \
                mock.patch.object(S.ctypes, "windll") as windll:
            self.assertFalse(self.m.start(S.SystemTunSpec(1888)))
        windll.shell32.ShellExecuteW.assert_not_called()
        self.assertIn("физический", self.m.status()["error"])

    def test_start_writes_files_and_calls_helper(self):
        if os.name != "nt":
            self.skipTest("Windows")
        import vless2socks.amneziawg as awg
        with mock.patch.object(awg, "ensure_mihomo", return_value=Path(MIHOMO)), \
                mock.patch.object(S.ctypes, "windll") as windll:
            windll.shell32.ShellExecuteW.return_value = 42
            ok = self.m.start(S.SystemTunSpec(1888, direct_programs=[XRAY], egress="Wi-Fi"))
        self.assertTrue(ok)
        args = windll.shell32.ShellExecuteW.call_args[0]
        self.assertEqual(args[1], "runas")
        self.assertIn("-TunName v2s-system", args[3])
        self.assertIn('-Egress "Wi-Fi"', args[3])
        cfg = json.loads((self.dir / "config.yaml").read_text("utf-8"))
        self.assertEqual(cfg["proxies"][0]["port"], 1888)
        self.assertEqual(json.loads((self.dir / "spec.json").read_text("utf-8"))["socks_port"], 1888)
        self.assertEqual((self.dir / "helper.ps1").read_text("utf-8-sig"), S.HELPER_PS1)


SECRET = "0123456789abcdef0123456789abcdef"


class ReloadTest(unittest.TestCase):
    """reload(): только подмена http_put - настоящих запросов к контроллеру нет."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.m = S.SystemTunManager(base_dir=self.dir)
        self.cfg_path = self.dir / "config.yaml"
        self.calls = []
        self.answer = (204, "")
        self.m.http_put = self._put
        self._spec_json()
        self._status("running")

    def tearDown(self):
        self.tmp.cleanup()

    def _put(self, url, body, headers, timeout):
        # что лежит в config.yaml в момент запроса: файл пишется только после ответа
        before = self.cfg_path.read_bytes() if self.cfg_path.exists() else None
        self.calls.append({"url": url, "body": body, "headers": dict(headers), "timeout": timeout, "file": before})
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer

    def _spec_json(self, **kw):
        data = {"socks_port": 1888, "tun_name": "v2s-system", "egress": "Wi-Fi", "started": 1700000000.0,
                "controller_port": 19090, "controller_secret": SECRET}
        data.update(kw)
        (self.dir / "spec.json").write_text(json.dumps(data), "utf-8")

    def _status(self, state, age=0.0):
        (self.dir / "status.json").write_text(json.dumps(
            {"state": state, "msg": "", "pid": 4242, "ts": int((time.time() - age) * 1000)}), "utf-8-sig")

    def _spec(self, **kw):
        kw.setdefault("socks_port", 1888)
        kw.setdefault("egress", "Wi-Fi")
        kw.setdefault("direct_hosts", {"kz2.un1.pro": ["1.2.3.4"]})
        return S.SystemTunSpec(**kw)

    def _text(self, **kw):
        """Текст конфига, который reload() должен отдать mihomo: контроллер - из spec.json запуска."""
        kw.setdefault("controller_port", 19090)
        kw.setdefault("controller_secret", SECRET)
        return json.dumps(S.build_config(self._spec(**kw)), ensure_ascii=False, indent=1)

    def test_not_running_no_request(self):
        for prepare in (lambda: (self.dir / "status.json").unlink(),
                        lambda: self._status("stopped"),
                        lambda: self._status("starting"),
                        lambda: self._status("running", age=S.HEARTBEAT_STALE + 5)):
            prepare()
            self.assertIs(self.m.reload(self._spec()), False)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.cfg_path.exists())
        self.assertIn("не работает", self.m.error)

    def test_put_url_auth_body_then_file(self):
        old = self._text(direct_hosts={})
        self.cfg_path.write_text(old, encoding="utf-8")
        spec = self._spec(direct_programs=[XRAY], direct_domains=["de1.un1.pro"])
        self.assertIs(self.m.reload(spec), True)
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual(call["url"], "http://127.0.0.1:19090/configs?force=true")
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {SECRET}")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["timeout"], S.RELOAD_TIMEOUT)
        self.assertEqual(S.RELOAD_TIMEOUT, 5.0)
        self.assertIsInstance(call["body"], bytes)
        body = json.loads(call["body"].decode("utf-8"))
        self.assertEqual(list(body), ["payload"])
        new = self._text(direct_programs=[XRAY], direct_domains=["de1.un1.pro"])
        self.assertEqual(body["payload"], new)
        sent = json.loads(body["payload"])
        self.assertEqual(sent["hosts"], {"kz2.un1.pro": ["1.2.3.4"]})
        self.assertIn(f"PROCESS-PATH,{XRAY},{S.DIRECT_PROXY}", sent["rules"])
        # контроллер в новом конфиге тот же - иначе следующий reload был бы невозможен
        self.assertEqual((sent["external-controller"], sent["secret"]), ("127.0.0.1:19090", SECRET))
        # в момент запроса в файле ещё старый конфиг, после успеха - новый
        self.assertEqual(call["file"].decode("utf-8").replace("\r\n", "\n"), old)
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), new)
        self.assertEqual(list(self.dir.glob("*.tmp")), [])

    def test_file_created_after_success_when_missing(self):
        self.assertIs(self.m.reload(self._spec()), True)
        self.assertIsNone(self.calls[0]["file"])
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), self._text())

    def test_same_config_no_request(self):
        self.cfg_path.write_text(self._text(), encoding="utf-8")
        before = self.cfg_path.read_bytes()
        self.assertIs(self.m.reload(self._spec()), True)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.cfg_path.read_bytes(), before)
        # второй reload после удачного PUT - тоже без запроса
        self.assertIs(self.m.reload(self._spec(direct_hosts={"kz2.un1.pro": ["4.3.2.1"]})), True)
        self.assertIs(self.m.reload(self._spec(direct_hosts={"kz2.un1.pro": ["4.3.2.1"]})), True)
        self.assertEqual(len(self.calls), 1)

    def test_controller_refuses_file_untouched(self):
        self.cfg_path.write_text(self._text(direct_hosts={}), encoding="utf-8")
        before = self.cfg_path.read_bytes()
        for code in (400, 401, 404, 500, 199, 300):
            self.answer = (code, '{"message": "плохой конфиг"}')
            self.assertIs(self.m.reload(self._spec()), False, code)
            self.assertIn(f"HTTP {code}", self.m.error)
            self.assertIn("плохой конфиг", self.m.error)
            self.assertEqual(self.cfg_path.read_bytes(), before, code)
        self.assertEqual(len(self.calls), 6)
        self.assertEqual(list(self.dir.glob("*.tmp")), [])
        # отказ не запоминается: контроллер ожил - тот же конфиг уходит снова
        self.answer = (204, "")
        self.assertIs(self.m.reload(self._spec()), True)
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), self._text())

    def test_controller_exception_file_untouched(self):
        self.cfg_path.write_text(self._text(direct_hosts={}), encoding="utf-8")
        before = self.cfg_path.read_bytes()
        for exc in (ConnectionRefusedError(10061, "отказано"), TimeoutError("timed out"), RuntimeError("boom")):
            self.answer = exc
            self.assertIs(self.m.reload(self._spec()), False)  # исключение наружу не выходит
            self.assertIn("не отвечает", self.m.error)
            self.assertEqual(self.cfg_path.read_bytes(), before)
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(self.m._reload_lock.locked())

    def test_no_file_created_on_failure(self):
        self.answer = (500, "")
        self.assertIs(self.m.reload(self._spec()), False)
        self.answer = OSError("нет соединения")
        self.assertIs(self.m.reload(self._spec()), False)
        self.assertFalse(self.cfg_path.exists())
        self.assertEqual(list(self.dir.glob("*.tmp")), [])

    def test_changed_port_tun_egress_no_request(self):
        for kw, word in (({"socks_port": 1999}, "порт"), ({"tun_name": "v2s-other"}, "имя адаптера"),
                         ({"egress": "Ethernet 2"}, "интерфейс")):
            self.assertIs(self.m.reload(self._spec(**kw)), False, kw)
            self.assertIn(word, self.m.error)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.cfg_path.exists())

    def test_empty_egress_and_tun_name_mean_current(self):
        # '' = автоопределение при запуске: берётся интерфейс и имя текущего запуска, а не перезапуск
        self.assertIs(self.m.reload(self._spec(egress="", tun_name="")), True)
        sent = json.loads(json.loads(self.calls[0]["body"])["payload"])
        direct = next(p for p in sent["proxies"] if p["name"] == S.DIRECT_PROXY)
        self.assertEqual(direct["interface-name"], "Wi-Fi")
        self.assertEqual(sent["tun"]["device"], "v2s-system")

    def test_controller_of_caller_spec_ignored(self):
        # адрес и секрет контроллера - только из spec.json запуска
        self.assertIs(self.m.reload(self._spec(controller_port=1, controller_secret="чужой")), True)
        self.assertEqual(self.calls[0]["url"], "http://127.0.0.1:19090/configs?force=true")
        self.assertEqual(self.calls[0]["headers"]["Authorization"], f"Bearer {SECRET}")

    def test_started_without_controller(self):
        for kw in ({"controller_port": 0}, {"controller_secret": ""}):
            self._spec_json(**kw)
            self.assertIs(self.m.reload(self._spec()), False, kw)
            self.assertIn("без контроллера", self.m.error)
        self.assertEqual(self.calls, [])

    def test_missing_or_broken_spec_json(self):
        spec_json = self.dir / "spec.json"
        for text in (None, "{не json", "[1, 2]", '{"socks_port": "abc", "controller_port": 19090}',
                     '{"socks_port": 1888, "controller_port": "x", "controller_secret": "s"}'):
            if text is None:
                spec_json.unlink()
            else:
                spec_json.write_text(text, "utf-8")
            self.assertIs(self.m.reload(self._spec()), False, text)
            self.assertTrue(self.m.error, text)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.cfg_path.exists())

    def test_broken_status_json_and_bad_spec_do_not_raise(self):
        self.assertIs(self.m.reload(self._spec(socks_port="abc")), False)
        (self.dir / "status.json").write_text('{"state": "running", "ts": "вчера"}', "utf-8")
        self.assertIs(self.m.reload(self._spec()), False)
        self.assertEqual(self.calls, [])

    def test_unreadable_config_yaml_does_not_block(self):
        # config.yaml - только образец для сравнения: битый файл (не UTF-8) не должен запрещать reload
        self.cfg_path.write_bytes(b"\xff\xfe\x00 not utf-8 \xff")
        self.assertIs(self.m.reload(self._spec()), True)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), self._text())

    def test_file_write_error_after_accept_is_success(self):
        # mihomo уже принял конфиг - ошибка записи образца не превращает успех в отказ
        with mock.patch.object(S, "_write_atomic", side_effect=PermissionError(13, "Отказано в доступе")):
            self.assertIs(self.m.reload(self._spec()), True)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.cfg_path.exists())
        self.assertIs(self.m.reload(self._spec()), True)  # образца нет - конфиг уходит ещё раз
        self.assertEqual(len(self.calls), 2)

    def test_secret_not_logged(self):
        with mock.patch.object(S, "log") as log:
            self.assertIs(self.m.reload(self._spec()), True)
            self.answer = (401, '{"message": "Unauthorized"}')
            self.assertIs(self.m.reload(self._spec(direct_hosts={})), False)
            self.answer = OSError("нет соединения")
            self.assertIs(self.m.reload(self._spec(direct_hosts={})), False)
            self._spec_json(socks_port="abc")
            self.assertIs(self.m.reload(self._spec()), False)
        self.assertTrue(log.method_calls)
        self.assertNotIn(SECRET, repr(log.method_calls))
        self.assertNotIn(SECRET, self.m.error)

    def test_module_reload_uses_manager(self):
        with mock.patch.object(S, "_manager", self.m):
            self.assertIs(S.reload(self._spec()), True)
            self.assertIs(S.reload(self._spec(socks_port=1999)), False)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("reload", S.__all__)

    def test_start_picks_controller_and_reload_sees_same_config(self):
        if os.name != "nt":
            self.skipTest("Windows")
        import vless2socks.amneziawg as awg
        (self.dir / "status.json").unlink()
        spec = self._spec(direct_programs=[XRAY], direct_domains=["de1.un1.pro"])
        with mock.patch.object(awg, "ensure_mihomo", return_value=Path(MIHOMO)), \
                mock.patch.object(S, "_free_port", return_value=19191), \
                mock.patch.object(S, "log") as log, \
                mock.patch.object(S.ctypes, "windll") as windll:
            windll.shell32.ShellExecuteW.return_value = 42
            self.assertTrue(self.m.start(spec))
        saved = json.loads((self.dir / "spec.json").read_text("utf-8"))
        self.assertEqual(saved["controller_port"], 19191)
        self.assertRegex(saved["controller_secret"], r"^[0-9a-f]{32}$")
        cfg = json.loads(self.cfg_path.read_text("utf-8"))
        self.assertEqual((cfg["external-controller"], cfg["secret"]), ("127.0.0.1:19191", saved["controller_secret"]))
        self.assertEqual(cfg["hosts"], {"kz2.un1.pro": ["1.2.3.4"]})
        # секрет - ни в журнале, ни в командной строке помощника
        self.assertNotIn(saved["controller_secret"], repr(log.method_calls))
        self.assertNotIn(saved["controller_secret"], repr(windll.shell32.ShellExecuteW.call_args))
        # тот же spec сразу после запуска: конфиг совпал с файлом - запроса нет
        self._status("running")
        self.assertIs(self.m.reload(spec), True)
        self.assertEqual(self.calls, [])
        # новые адреса - запрос на выбранный при запуске порт
        self.assertIs(self.m.reload(self._spec(direct_hosts={"kz2.un1.pro": ["4.3.2.1"]})), True)
        self.assertEqual(self.calls[0]["url"], "http://127.0.0.1:19191/configs?force=true")
        self.assertEqual(self.calls[0]["headers"]["Authorization"], f"Bearer {saved['controller_secret']}")


if __name__ == "__main__":
    unittest.main()
