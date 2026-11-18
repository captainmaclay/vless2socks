"""host_web Backup / WSL isolation / Update ops (host_web/backup.py, wsl.py, update.py) over fake apps.

No real WSL, registry, network, download or exit: backup_manager's export / restore / wipe and autostart are mocked
(the password and the folder use the real backup_manager over the tests' temp .env / settings.json, tests/__init__.py);
WSL goes through host_web.wsl.modules() (patched to fakes) and check_port (patched); the updater's download /
launch_swap / current_version are mocks and the fake app's after() runs the callback at once."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autostart
import backup_manager
import host_web
import settings_manager
import updater
from host_web import WebError, call, handle
from host_web import backup as hb
from host_web import update as hu
from host_web import wsl as hw


def fp(p: str) -> str:
    return backup_manager.compute_password_fingerprint(p)


class Recorder:
    """Methods named in NAMES record their calls; nothing else exists (hasattr checks of host_web stay False)."""
    NAMES = ()

    def __init__(self):
        self.calls: list = []
        for n in self.NAMES:
            setattr(self, n, (lambda name: (lambda *a, **k: self.calls.append(name)))(n))

    def after(self, ms, fn=None, *a):
        if fn is not None:
            fn(*a)

    def after_idle(self, fn):
        fn()


class BackupApp(Recorder):
    NAMES = ("save_all", "stop_all", "_load_saved_data", "_tray_refresh_menu", "refresh_current_page_tabs",
             "on_groups_changed", "_update_header_stats", "refresh_overview")

    def __init__(self):
        super().__init__()
        self.current_page = 3
        self.events: list = []

    def apply_telegram_port(self, port):
        self.calls.append(("tg_port", int(port)))

    def _mod_event(self, name, data):
        self.events.append(name)


# ───────────────────────────── backup.* ─────────────────────────────
class HostWebBackupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_hw_backup_"))
        settings_manager.save_settings({})
        self.patches = [
            mock.patch.object(backup_manager, "ENV_FILE", self.tmp / ".env"),
            mock.patch.object(backup_manager, "DEFAULT_BACKUP_DIR", self.tmp / "backups"),
            mock.patch.object(host_web, "token_path", return_value=self.tmp / "web_token"),
            mock.patch.object(autostart, "sync_from_settings", return_value=True),
        ]
        for p in self.patches:
            p.start()
        settings_manager.set_setting("backup_dir", str(self.tmp / "backups"))   # DEFAULT_SETTINGS has its own default
        self.app = BackupApp()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def _hbak(self, folder: Path, name: str, size=2048) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        f = folder / name
        f.write_bytes(b"HBAK\x01" + b"\0" * size)
        return f

    def test_get_defaults_and_no_password(self):
        d = call(self.app, "backup.get")
        self.assertEqual(d["dir"], str(self.tmp / "backups"))
        self.assertEqual(d["default_dir"], str(self.tmp / "backups"))
        self.assertFalse(d["auto_enabled"])
        self.assertEqual(d["interval_hours"], 24.0)
        self.assertEqual(d["last_backup_time"], "-")
        self.assertFalse(d["has_password"])
        self.assertEqual(d["fingerprint"], "")

    def test_set_password_never_echoes(self):
        r = call(self.app, "backup.set_password", {"password": "  top secret  "})
        self.assertEqual(r["has_password"], True)
        self.assertEqual(r["fingerprint"], fp("top secret"))
        self.assertNotIn("top secret", json.dumps(r))
        d = call(self.app, "backup.get")
        self.assertNotIn("top secret", json.dumps(d))
        self.assertEqual(d["fingerprint"], fp("top secret"))
        self.assertEqual(backup_manager.load_backup_password(), "top secret")
        with self.assertRaises(WebError) as cm:
            call(self.app, "backup.set_password", {"password": "   "})
        self.assertEqual(cm.exception.code, "bad_args")

    def test_set_dir_auto_interval(self):
        d = call(self.app, "backup.set", {"dir": str(self.tmp / "other"), "auto_enabled": True, "interval_hours": 12.0})
        self.assertEqual(d["dir"], str(self.tmp / "other"))
        self.assertTrue(d["auto_enabled"])
        self.assertEqual(d["interval_hours"], 12.0)
        self.assertEqual(settings_manager.get_setting("backup_interval_hours"), 12)      # whole hours as int (Tk)
        self.assertTrue(settings_manager.get_setting("auto_backup_enabled"))
        call(self.app, "backup.set", {"interval_hours": 1.5})
        self.assertEqual(settings_manager.get_setting("backup_interval_hours"), 1.5)
        for bad in ({"interval_hours": 0}, {"interval_hours": "x"}, {"interval_hours": 24 * 366}, {"dir": "  "}):
            with self.assertRaises(WebError) as cm:
                call(self.app, "backup.set", bad)
            self.assertEqual(cm.exception.code, "bad_args", bad)
        self.assertEqual(call(self.app, "backup.get")["interval_hours"], 1.5)      # a refused change keeps the value

    def test_list_saved_and_given_dir(self):
        self._hbak(self.tmp / "backups", "a.hbak")
        self._hbak(self.tmp / "x", "b.hbak", 4096)
        (self.tmp / "backups" / "note.txt").write_text("x")
        d = call(self.app, "backup.list")
        self.assertEqual([i["filename"] for i in d["items"]], ["a.hbak"])
        self.assertEqual(set(d["items"][0]), {"filename", "path", "size_kb", "modified"})
        d = call(self.app, "backup.list", {"dir": str(self.tmp / "x")})
        self.assertEqual(d["dir"], str(self.tmp / "x"))
        self.assertEqual(d["items"][0]["path"], str(self.tmp / "x" / "b.hbak"))
        self.assertEqual(call(self.app, "backup.list", {"dir": str(self.tmp / "nope")})["items"], [])

    def test_export_needs_a_password_saves_all_first(self):
        with self.assertRaises(WebError) as cm:
            call(self.app, "backup.export")
        self.assertEqual(cm.exception.code, "need_password")
        out = self.tmp / "backups" / "vless2socks_backup_1.hbak"
        seen = {}

        def export(pwd, dest_dir=None):
            seen.update(pwd=pwd, dest=dest_dir, saved="save_all" in self.app.calls)
            settings_manager.set_setting("last_backup_time", "2026-11-14 10:00:00")
            return out
        with mock.patch.object(backup_manager, "export_encrypted_backup", side_effect=export):
            r = call(self.app, "backup.export", {"password": "once"})
            self.assertEqual(seen, {"pwd": "once", "dest": self.tmp / "backups", "saved": True})
            self.assertEqual(r, {"path": str(out), "filename": out.name, "last_backup_time": "2026-11-14 10:00:00",
                                 "ok": True})
            self.assertFalse(call(self.app, "backup.get")["has_password"])            # a one-off password is not kept
            backup_manager.save_backup_password("saved")
            call(self.app, "backup.export", {"dir": str(self.tmp / "y")})
            self.assertEqual(seen["pwd"], "saved")
            self.assertEqual(seen["dest"], self.tmp / "y")
        with mock.patch.object(backup_manager, "export_encrypted_backup", side_effect=OSError("disk full")):
            with self.assertRaises(WebError) as cm:
                call(self.app, "backup.export")
            self.assertEqual(cm.exception.code, "io")

    def test_restore_reloads_the_host(self):
        f = self._hbak(self.tmp / "backups", "r.hbak")
        backup_manager.save_backup_password("pw")
        with mock.patch.object(backup_manager, "restore_encrypted_backup", return_value=7) as rs:
            r = call(self.app, "backup.restore", {"path": str(f)})
        rs.assert_called_once_with(str(f), "pw")
        self.assertEqual(r["count"], 7)
        self.assertEqual(r["warnings"], [])
        for name in ("stop_all", "_load_saved_data", "_tray_refresh_menu", "refresh_current_page_tabs",
                     "on_groups_changed", "_update_header_stats"):
            self.assertIn(name, self.app.calls)
        self.assertEqual(self.app.current_page, 0)
        self.assertIn("backup_restored", self.app.events)
        self.assertTrue(settings_manager.get_setting("telegram_proxy_port_migrated"))

    def test_restore_refusals(self):
        f = self._hbak(self.tmp / "backups", "r.hbak")
        cases = [({}, "bad_args"), ({"path": str(self.tmp / "missing.hbak")}, "not_found"),
                 ({"path": str(f)}, "need_password")]
        for args, code in cases:
            with self.assertRaises(WebError) as cm:
                call(self.app, "backup.restore", args)
            self.assertEqual(cm.exception.code, code, args)
        with mock.patch.object(backup_manager, "restore_encrypted_backup", side_effect=ValueError("Invalid magic")):
            with self.assertRaises(WebError) as cm:
                call(self.app, "backup.restore", {"path": str(f), "password": "bad"})
        self.assertEqual(cm.exception.code, "bad_password")
        self.assertIn(hb.BAD_PWD, cm.exception.text)
        self.assertNotIn("stop_all", self.app.calls)                                   # nothing reloaded

    def test_wipe_needs_delete(self):
        backup_manager.save_backup_password("pw")
        with mock.patch.object(backup_manager, "wipe_all_sensitive_data") as wipe:
            with self.assertRaises(WebError) as cm:
                call(self.app, "backup.wipe", {"confirm": "delete"})
            self.assertEqual(cm.exception.code, "bad_args")
            wipe.assert_not_called()
            r = call(self.app, "backup.wipe", {"confirm": "DELETE"})
        wipe.assert_called_once()
        self.assertIs(wipe.call_args.kwargs["stop_all_callback"], self.app.stop_all)
        self.assertTrue(r["wiped"])
        self.assertIn("_load_saved_data", self.app.calls)
        self.assertEqual(self.app.current_page, 0)

    def test_danger_ops_need_the_token(self):
        for op_name, args in (("backup.restore", {"path": "x"}), ("backup.wipe", {"confirm": "DELETE"})):
            d = json.loads(handle(self.app, json.dumps({"op": op_name, "args": args})))
            self.assertEqual(d["code"], "token", op_name)
        d = json.loads(handle(self.app, json.dumps({"op": "backup.wipe", "args": {"confirm": "no"},
                                                    "token": host_web.token()})))
        self.assertEqual(d["code"], "bad_args")
        d = json.loads(handle(self.app, json.dumps({"op": "backup.get"})))
        self.assertTrue(d["ok"])


# ───────────────────────────── wsl.* ─────────────────────────────
class FakeDetector:
    def __init__(self, installed=True, distro="Ubuntu-24.04"):
        self.installed, self.distro = installed, distro

    def is_wsl_installed(self):
        return self.installed

    def get_active_distro(self):
        return self.distro


class FakeFirewall:
    def __init__(self):
        self.active, self.calls, self.ok = False, [], True

    def check_wsl_isolation_active(self, distro=None):
        self.calls.append(("check", distro))
        return self.active

    def apply_wsl_isolation(self, port):
        self.calls.append(("apply", port))
        self.active = self.ok
        return self.ok

    def remove_wsl_isolation(self, full_clean=False):
        self.calls.append(("remove", full_clean))
        self.active = False
        return True


class FakeTester:
    def __init__(self):
        self.gate = None

    def run_isolation_audit(self, host, port, log_callback):
        if self.gate is not None:
            self.gate.wait(5)
        log_callback("INFO", f"probe {host}:{port}")
        return {"dns_leak_protected": True, "direct_leak_detected": False, "status": "isolated"}


class WslApp:
    def __init__(self):
        self.tk_log: list = []
        self.instances = []

    def _wsl_log(self, level, msg):
        self.tk_log.append((level, msg))


class FakeNode:
    def __init__(self, sid, port, running, name="n"):
        self.cfg = {"sid": sid}
        self.running = running
        self._port, self._name = port, name

    def get_listen(self):
        return ("127.0.0.1", self._port)

    def get_display_name(self):
        return self._name


class HostWebWslTest(unittest.TestCase):
    def setUp(self):
        hw.reset()
        self.det, self.fw, self.tester = FakeDetector(), FakeFirewall(), FakeTester()
        self.mods = (self.det, self.fw, self.tester)
        self.patches = [mock.patch.object(hw, "modules", side_effect=lambda: self.mods),
                        mock.patch.object(hw, "check_port", side_effect=lambda p: (p == 1015, 2))]
        for p in self.patches:
            p.start()
        self.app = WslApp()

    def tearDown(self):
        if self.tester.gate is not None:
            self.tester.gate.set()
        self.wait()
        for p in reversed(self.patches):
            p.stop()
        hw.reset()

    def wait(self, timeout=5.0) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            d = call(self.app, "wsl.log")
            if d["busy"] is None:
                return d
            time.sleep(0.01)
        self.fail("a WSL job did not finish")

    def test_status_without_refresh_touches_no_wsl(self):
        with mock.patch.object(hw, "modules", side_effect=AssertionError("WSL touched")):
            d = call(self.app, "wsl.status", {"port": 1015})
        self.assertIsNone(d["installed"])
        self.assertIsNone(d["checked_at"])
        self.assertEqual(d["port"], {"port": 1015, "ok": True, "latency_ms": 2})
        self.assertIsNone(d["job"])
        self.assertIsNone(d["busy"])
        self.assertIsNone(call(self.app, "wsl.status")["port"])

    def test_refresh_job(self):
        d = call(self.app, "wsl.status", {"refresh": True})
        self.assertEqual(d["job"], "w1")
        self.wait()
        d = call(self.app, "wsl.status")
        self.assertEqual((d["module"], d["installed"], d["distro"], d["kernel_isolation"]),
                         (True, True, "Ubuntu-24.04", False))
        self.assertEqual(d["port"], {"port": 1015, "ok": True, "latency_ms": 2})
        self.assertIsNotNone(d["checked_at"])
        self.assertIn(("check", "Ubuntu-24.04"), self.fw.calls)

    def test_not_installed_and_no_module(self):
        self.det.installed = False
        call(self.app, "wsl.status", {"refresh": True})
        self.wait()
        d = call(self.app, "wsl.status")
        self.assertEqual((d["installed"], d["kernel_isolation"], d["distro"]), (False, None, ""))
        hw.reset()
        self.mods = None
        call(self.app, "wsl.apply", {"port": 1015})
        log = self.wait()
        self.assertEqual(log["jobs"][-1]["ok"], False)
        self.assertIn("Модуль wsl-proxy-isolation недоступен.", [x["msg"] for x in log["lines"]])
        self.assertIs(call(self.app, "wsl.status")["module"], False)

    def test_apply_logs_mirrors_tk_and_refreshes(self):
        r = call(self.app, "wsl.apply", {"port": "1015"})
        self.assertEqual(r, {"job": "w1", "action": "apply", "ok": True})
        log = self.wait()
        self.assertIn(("apply", 1015), self.fw.calls)
        msgs = [x["msg"] for x in log["lines"]]
        self.assertEqual(msgs[0], "=== Применение изоляции WSL2 на порт 1015 ===")
        self.assertIn("✓ Сетевая тюрьма успешно активирована на порт 1015!", msgs)
        self.assertEqual([x["seq"] for x in log["lines"]], list(range(1, len(msgs) + 1)))
        self.assertEqual(self.app.tk_log, [(x["level"], x["msg"]) for x in log["lines"]])
        job = log["jobs"][-1]
        self.assertEqual((job["state"], job["ok"], job["port"]), ("done", True, 1015))
        self.assertEqual(job["result"]["message"], "Правила сетевой изоляции WSL2 успешно применены!")
        self.assertTrue(call(self.app, "wsl.status")["kernel_isolation"])
        since = call(self.app, "wsl.log", {"since": 2})
        self.assertEqual([x["seq"] for x in since["lines"]], list(range(3, len(msgs) + 1)))

    def test_apply_failure(self):
        self.fw.ok = False
        call(self.app, "wsl.apply", {"port": 1015})
        log = self.wait()
        self.assertFalse(log["jobs"][-1]["ok"])
        self.assertIn("✕ Ошибка применения правил изоляции ядра Linux.", [x["msg"] for x in log["lines"]])

    def test_one_job_at_a_time_and_audit(self):
        import threading
        self.tester.gate = threading.Event()
        call(self.app, "wsl.audit", {"port": 1015})
        with self.assertRaises(WebError) as cm:
            call(self.app, "wsl.apply", {"port": 1015})
        self.assertEqual(cm.exception.code, "busy")
        self.assertIn("уже выполняется: audit", cm.exception.text)
        d = call(self.app, "wsl.status", {"refresh": True})                 # refresh during a job: no second job
        self.assertIsNone(d["job"])
        self.assertEqual(d["busy"]["action"], "audit")
        self.tester.gate.set()
        log = self.wait()
        self.assertEqual(log["jobs"][-1]["result"],
                         {"dns_leak_protected": True, "direct_leak_detected": False, "verdict": "isolated"})
        self.assertIn("probe 127.0.0.1:1015", [x["msg"] for x in log["lines"]])
        st = call(self.app, "wsl.status")
        self.assertEqual((st["dns_protected"], st["direct_leak"], st["verdict"]), (True, False, "isolated"))

    def test_remove_needs_confirm_full_clean(self):
        with self.assertRaises(WebError):
            call(self.app, "wsl.remove", {"confirm": "yes"})
        call(self.app, "wsl.remove", {"confirm": True, "full_clean": True})
        log = self.wait()
        self.assertIn(("remove", True), self.fw.calls)
        msgs = [x["msg"] for x in log["lines"]]
        self.assertTrue(any(m.startswith("Полная очистка") for m in msgs))
        self.assertEqual(log["jobs"][-1]["result"], {"full_clean": True})
        call(self.app, "wsl.remove", {"confirm": True})
        self.wait()
        self.assertEqual(self.fw.calls[-2:][0], ("remove", False))

    def test_port_validation(self):
        for bad in ("x", 0, 70000, ""):
            with self.assertRaises(WebError) as cm:
                call(self.app, "wsl.apply", {"port": bad})
            self.assertEqual(cm.exception.code, "bad_args", bad)

    def test_active_port(self):
        self.assertEqual(call(self.app, "wsl.active_port")["found"], False)
        self.app.instances = [FakeNode("Proxy-1", 1081, False), FakeNode("Proxy-2", 1082, True, "DE")]
        r = call(self.app, "wsl.active_port")
        self.assertEqual((r["port"], r["sid"], r["name"], r["found"]), (1082, "Proxy-2", "DE", True))

    def test_clear_log_and_epoch(self):
        call(self.app, "wsl.apply", {"port": 1015})
        d = self.wait()
        self.assertTrue(d["lines"])
        epoch = d["epoch"]
        self.assertEqual(call(self.app, "wsl.clear_log")["seq"], d["seq"])
        d2 = call(self.app, "wsl.log")
        self.assertEqual((d2["lines"], d2["seq"], d2["epoch"]), ([], d["seq"], epoch))
        hw.reset()
        self.assertEqual(call(self.app, "wsl.log")["seq"], 0)


# ───────────────────────────── update.* ─────────────────────────────
def release(v="9.9.9"):
    return updater.ReleaseInfo(version=v, tag=f"v{v}", page_url=f"https://example.invalid/releases/v{v}",
                               exe_url="https://example.invalid/x.exe", exe_size=10, notes="notes")


class UpdateApp(Recorder):
    NAMES = ("_refresh_update_ui", "_on_update_ready")

    def __init__(self):
        super().__init__()
        self._update_result = None
        self._update_checking = False
        self._update_downloading = False
        self._update_status = ""
        self.logs: list = []

    def check_updates_now(self, manual=False):
        self.calls.append(("check", manual))
        self._update_checking = True

    def update_available(self):
        r = self._update_result
        return r.latest if r is not None and r.available and not r.error else None

    def _set_update_status(self, text):
        self._update_status = text

    def _subscription_fallback_proxies(self):
        return ["socks5h://127.0.0.1:1081"]

    def _log(self, msg):
        self.logs.append(msg)


class HostWebUpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_hw_update_"))
        self.patches = [mock.patch.object(updater, "current_version", return_value="1.4.2"),
                        mock.patch.object(updater, "download_dir", return_value=str(self.tmp)),
                        mock.patch.object(updater, "download", side_effect=AssertionError("network")),
                        mock.patch.object(updater, "launch_swap", side_effect=AssertionError("swap")),
                        mock.patch.object(host_web, "token_path", return_value=self.tmp / "web_token"),
                        mock.patch.object(hu, "_frozen", return_value=False)]
        for p in self.patches:
            p.start()
        self.app = UpdateApp()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def test_state_phases(self):
        d = call(self.app, "update.state")
        self.assertEqual((d["current"], d["phase"], d["latest"], d["available"], d["frozen"]),
                         ("1.4.2", "not_checked", None, False, False))
        self.assertEqual(d["status_text"], "Ещё не проверялось.")
        self.app._update_result = updater.CheckResult(current="1.4.2", latest=release("1.4.2"), available=False)
        self.assertEqual(call(self.app, "update.state")["phase"], "up_to_date")
        self.app._update_result = updater.CheckResult(current="1.4.2", error="timed out")
        d = call(self.app, "update.state")
        self.assertEqual((d["phase"], d["error"]), ("error", "timed out"))
        self.app._update_result = updater.CheckResult(current="1.4.2", latest=release(), available=True)
        d = call(self.app, "update.state")
        self.assertEqual((d["phase"], d["available"]), ("available", True))
        self.assertEqual(d["latest"], {"version": "9.9.9", "tag": "v9.9.9",
                                       "page_url": "https://example.invalid/releases/v9.9.9", "notes": "notes"})
        self.app._update_checking = True
        self.assertEqual(call(self.app, "update.state")["phase"], "checking")

    def test_check_starts_once(self):
        r = call(self.app, "update.check")
        self.assertTrue(r["started"])
        self.assertEqual(self.app.calls, [("check", True)])
        self.assertEqual(r["phase"], "checking")
        r = call(self.app, "update.check")
        self.assertFalse(r["started"])
        self.assertEqual(self.app.calls, [("check", True)])

    def test_start_refusals_and_source_tree(self):
        with self.assertRaises(WebError) as cm:
            call(self.app, "update.start", {})
        self.assertEqual(cm.exception.code, "bad_args")
        with self.assertRaises(WebError) as cm:
            call(self.app, "update.start", {"confirm": True})
        self.assertEqual(cm.exception.code, "no_update")
        self.app._update_result = updater.CheckResult(current="1.4.2", latest=release(), available=True)
        r = call(self.app, "update.start", {"confirm": True})
        self.assertEqual(r, {"frozen": False, "open_url": "https://example.invalid/releases/v9.9.9",
                             "version": "9.9.9", "ok": True})
        self.assertFalse(self.app._update_downloading)
        self.app._update_downloading = True
        with self.assertRaises(WebError) as cm:
            call(self.app, "update.start", {"confirm": True})
        self.assertEqual(cm.exception.code, "busy")
        d = json.loads(handle(self.app, json.dumps({"op": "update.start", "args": {"confirm": True}})))
        self.assertEqual(d["code"], "token")

    def _frozen_start(self, download, swap):
        self.app._update_result = updater.CheckResult(current="1.4.2", latest=release(), available=True)
        with mock.patch.object(hu, "_frozen", return_value=True), \
                mock.patch.object(updater, "download", side_effect=download) as dl, \
                mock.patch.object(updater, "launch_swap", side_effect=swap) as sw, \
                mock.patch.object(hu.sys, "executable", str(self.tmp / "vless2socks.exe")):
            r = call(self.app, "update.start", {"confirm": True})
            end = time.time() + 5
            while time.time() < end and not ("_on_update_ready" in self.app.calls or hu._phase(self.app) == "failed"):
                time.sleep(0.01)
        return r, dl, sw

    def test_frozen_download_swap_ready(self):
        def download(info, dest, proxies, progress=None):
            progress(5, 10)
            return dest
        r, dl, sw = self._frozen_start(download, lambda new, target: "swap.cmd")
        self.assertEqual((r["frozen"], r["started"], r["version"]), (True, True, "9.9.9"))
        dest = str(Path(self.tmp) / "vless2socks-9.9.9.exe")
        self.assertEqual(dl.call_args.args[1:3], (dest, ["socks5h://127.0.0.1:1081"]))
        sw.assert_called_once_with(dest, str(self.tmp / "vless2socks.exe"))
        self.assertIn("_refresh_update_ui", self.app.calls)
        self.assertIn("_on_update_ready", self.app.calls)
        self.assertEqual(hu._phase(self.app), "restarting")
        self.assertEqual(self.app._update_pct, 50)

    def test_frozen_download_failure(self):
        def download(*a, **k):
            raise OSError("sha256 mismatch")
        self._frozen_start(download, lambda *a: "x")
        d = call(self.app, "update.state")
        self.assertEqual((d["phase"], d["downloading"]), ("failed", False))
        self.assertIn("sha256 mismatch", self.app._update_status)
        self.assertNotIn("_on_update_ready", self.app.calls)
        # a new check clears the web failure
        call(self.app, "update.check")
        self.assertEqual(call(self.app, "update.state")["phase"], "checking")


if __name__ == "__main__":
    unittest.main()
