"""store.py of mod "profiles" (MODS_STAGE4_PLAN.md 5.B step 2): load -> change -> save on a file of its own, and
handle_ipc with the replies the host's _ipc_sp_apply gave before stage 4. The host is a fake: no port is touched."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import profile_tails
import store as store_mod
import system_profiles as sp

NODES = [{"sid": "Proxy-3", "port": 1015, "listen": "127.0.0.1:1015", "name": "SP1", "running": True, "healthy": True,
          "ip": "1.1.1.1", "country": "Finland", "system_proxy": True, "on_bridge": False, "ip_shown": "1.1.1.1",
          "ip_at": 5, "ip_confirmed": True, "order": 1, "work_proxy": False},
         {"sid": "Proxy-4", "port": 1016, "listen": "127.0.0.1:1016", "name": "Plain", "running": True,
          "healthy": True, "ip": "", "country": "", "system_proxy": False}]


class FakeHost:
    def __init__(self, nodes=NODES):
        self.nodes = nodes
        self.checks = []
        self.check_reply = {"ok": True}

    def node_list(self):
        return self.nodes

    def node_check_ip(self, port, bridge=False):
        self.checks.append((port, bridge))
        return self.check_reply


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "system_profiles.json"
        self.host = FakeHost()
        self.running = []
        self.tails_calls = []
        self.scan = {}
        self.store = store_mod.Store(
            self.host, self.path, running=lambda pid: list(self.running), tails_run=self._tails,
            quick_scan=lambda pid: self.scan.get(pid, []), spawn=lambda fn, name="": fn())

    def _tails(self, pid, clean=True):
        self.tails_calls.append((pid, clean))
        return {"state": "clean", "tails": [], "failed": [], "backup": "", "checked_at": 1}

    def data(self):
        return sp.load(self.path)

    def ipc(self, line):
        return json.loads(self.store.handle_ipc(line))

    def pinned(self):
        p = self.store.create()
        self.store.pin(p["id"], 1015)
        return p["id"]


class OperationsTest(Base):
    def test_create_takes_the_smallest_free_number(self):
        self.assertEqual(self.store.create()["id"], 1)
        self.assertEqual(self.store.create()["id"], 2)
        self.assertEqual(len(self.data()["profiles"]), 2)

    def test_a_number_with_tails_on_disk_is_skipped_and_locked(self):
        self.scan[1] = [{"kind": "dir", "path": "x", "side": "windows", "note": ""}]
        self.assertEqual(self.store.create()["id"], 2)
        self.assertEqual([r["id"] for r in self.data()["retired"]], [1])

    def test_logical_number_is_swapped(self):
        a, b = self.store.create()["id"], self.store.create()["id"]
        with mock.patch.object(sp, "rename_shortcuts") as rename:
            self.store.set_logical(a, "2")
        rename.assert_called_once_with({a: (1, 2), b: (2, 1)})     # the shortcuts follow
        by = {p["id"]: p["logical"] for p in self.data()["profiles"]}
        self.assertEqual(by, {a: 2, b: 1})

    def test_shortcuts_go_back_when_the_save_fails(self):
        a, b = self.store.create()["id"], self.store.create()["id"]
        with mock.patch.object(sp, "rename_shortcuts") as rename, \
             mock.patch.object(sp, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.set_logical(a, "2")
        self.assertEqual(rename.call_args_list[-1], mock.call({a: (2, 1), b: (1, 2)}))
        self.assertEqual(sp.get(self.data(), a)["logical"], 1)

    def test_bad_logical_number_is_refused(self):
        a = self.store.create()["id"]
        for bad in ("0", "x", ""):
            with self.assertRaises(sp.SystemProfileError) as c:
                self.store.set_logical(a, bad)
            self.assertEqual(c.exception.code, "bad_logical")

    def test_email_equal_to_the_detected_one_clears_the_manual_label(self):
        """5.E 7: the host ends the inline edit at once; this is what the next push shows."""
        a = self.store.create()["id"]
        self.store.set_email(a, "real@b.c")
        self.store.set_email_manual(a, "typed@b.c")
        p = sp.get(self.data(), a)
        self.assertEqual(sp.shown_email(p), "typed@b.c")
        self.store.set_email_manual(a, "real@b.c")
        p = sp.get(self.data(), a)
        self.assertEqual(p.get("email_manual", ""), "")
        self.assertEqual(sp.shown_email(p), "real@b.c")

    def test_bad_manual_ip_leaves_the_file_alone(self):
        a = self.store.create()["id"]
        before = self.path.read_bytes()
        with self.assertRaises(sp.SystemProfileError):
            self.store.set_manual_ip(a, "not-an-ip")
        self.assertEqual(self.path.read_bytes(), before)
        self.store.set_manual_ip(a, "1.2.3.4")
        self.assertEqual(sp.get(self.data(), a)["manual_ip"], "1.2.3.4")

    def test_name_and_positions(self):
        a, b = self.store.create()["id"], self.store.create()["id"]
        self.store.set_name(a, "Work")
        self.store.set_positions([b, a])
        d = self.data()
        self.assertEqual(sp.get(d, a)["name"], "Work")
        self.assertLess(sp.get(d, b)["dnd_pos"], sp.get(d, a)["dnd_pos"])

    def test_pin_is_checked_against_node_list(self):
        a = self.store.create()["id"]
        with self.assertRaises(sp.SystemProfileError):
            self.store.pin(a, 1016)                                # no System_Proxy flag
        with self.assertRaises(sp.SystemProfileError) as c:
            self.store.pin(a, 9999)
        self.assertEqual(c.exception.code, "node_not_found")
        self.store.pin(a, 1015)
        p = sp.get(self.data(), a)
        self.assertEqual((p["pinned_port"], p["pinned_sid"]), (1015, "Proxy-3"))

    def test_pin_without_the_host_is_refused(self):
        a = self.store.create()["id"]
        self.host.nodes = None
        with self.assertRaises(sp.SystemProfileError) as c:
            self.store.pin(a, 1015)
        self.assertEqual(c.exception.code, "host_down")

    def test_unpin_needs_the_set_stopped(self):
        a = self.pinned()
        self.running = ["claude.exe"]
        with self.assertRaises(store_mod.SetRunning) as c:
            self.store.unpin(a)
        self.assertEqual(c.exception.processes, ["claude.exe"])
        self.assertEqual(sp.get(self.data(), a)["pinned_port"], 1015)
        self.running = []
        self.assertEqual(self.store.unpin(a), 1015)
        self.assertIsNone(sp.get(self.data(), a)["pinned_port"])

    def test_delete_cleans_tails_and_frees_the_number(self):
        a = self.store.create()["id"]
        self.store.delete(a)
        self.assertEqual(self.tails_calls, [(a, True)])
        self.assertEqual(self.data()["profiles"], [])
        self.assertEqual(self.data()["retired"], [])              # "clean": number free again

    def test_pinned_profile_cannot_be_deleted(self):
        a = self.pinned()
        with self.assertRaises(sp.SystemProfileError):
            self.store.delete(a)
        self.assertEqual(self.tails_calls, [])

    def test_link_node_sids_writes_only_when_something_changed(self):
        a = self.pinned()

        def forget(d):
            sp.get(d, a)["pinned_sid"] = ""
        self.store.change(forget)
        self.assertTrue(self.store.link_node_sids())
        self.assertEqual(sp.get(self.data(), a)["pinned_sid"], "Proxy-3")
        stamp = self.path.stat().st_mtime_ns
        self.assertFalse(self.store.link_node_sids())
        self.assertEqual(self.path.stat().st_mtime_ns, stamp)
        self.host.nodes = None
        self.assertFalse(self.store.link_node_sids())

    def test_listeners_hear_every_change_and_a_broken_one_is_harmless(self):
        heard = []
        self.store.add_listener(lambda: 1 / 0)
        self.store.add_listener(lambda: heard.append(1))
        self.store.create()
        self.assertEqual(heard, [1])


class OutsideWritesTest(Base):
    """5.E 11: agents and the scripts' file fallback write the file while the mod runs."""

    def _write_outside(self, change):
        d = sp.load(self.path)
        change(d)
        sp.save(d, self.path)
        st = self.path.stat()                                      # mtime resolution must not hide the write
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    def test_outside_write_is_seen_and_our_own_is_not(self):
        a = self.store.create()["id"]
        self.store.poll()
        self.assertFalse(self.store.poll())
        self.store.set_name(a, "Mine")
        self.assertFalse(self.store.poll())                        # our own save
        self._write_outside(lambda d: sp.set_email(d, a, "x@y.z"))
        self.assertTrue(self.store.poll())
        self.assertFalse(self.store.poll())

    def test_no_stale_overwrite(self):
        a = self.store.create()["id"]
        self._write_outside(lambda d: sp.set_email(d, a, "agent@b.c"))
        self.store.set_name(a, "Mine")                             # with no poll in between
        p = sp.get(self.data(), a)
        self.assertEqual((p["email"], p["name"]), ("agent@b.c", "Mine"))

    def test_broken_file_is_never_reset(self):
        a = self.store.create()["id"]
        self.path.write_text("{broken", encoding="utf-8")
        data, err = self.store.read()
        self.assertTrue(err)
        self.assertEqual(data["profiles"], [])
        with self.assertRaises(sp.SystemProfileError) as c:
            self.store.set_name(a, "x")
        self.assertEqual(c.exception.code, "readonly")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")


class HandleIpcTest(Base):
    def test_unknown_and_empty(self):
        self.assertEqual(self.store.handle_ipc("NODE_LIST"), "UNKNOWN")
        self.assertEqual(self.store.handle_ipc(""), "UNKNOWN")

    def test_bad_arguments(self):
        for line in ("SP_SET_EMAIL", "SP_PIN x 1015", "SP_SET_ORDER 1,x", "SP_SET_ORDER", "SP_DELETE"):
            self.assertEqual(self.ipc(line), {"ok": False, "error": "bad arguments"}, line)

    def test_get_system_profiles_shape(self):
        a = self.pinned()
        b = self.store.create()["id"]
        r = self.ipc("GET_SYSTEM_PROFILES")
        self.assertTrue(r["ok"])
        self.assertIsNone(r["error"])
        by = {p["id"]: p for p in r["profiles"]}
        self.assertEqual(by[a]["node"]["sid"], "Proxy-3")
        self.assertEqual(by[a]["node"]["ip_shown"], "1.1.1.1")
        self.assertNotIn("order", by[a]["node"])
        self.assertIsNone(by[b]["node"])

    def test_get_without_the_host_has_no_node_part(self):
        a = self.pinned()
        self.host.nodes = None
        self.assertIsNone(self.ipc("GET_SYSTEM_PROFILES")["profiles"][0]["node"])
        self.assertEqual(self.ipc("GET_SYSTEM_PROFILES")["profiles"][0]["id"], a)

    def test_get_on_a_broken_file_reports_it(self):
        self.path.write_text("{broken", encoding="utf-8")
        r = self.ipc("GET_SYSTEM_PROFILES")
        self.assertEqual(r["profiles"], [])
        self.assertTrue(r["error"])

    def test_set_email_returns_the_profile(self):
        a = self.store.create()["id"]
        r = self.ipc(f"SP_SET_EMAIL {a} a@b.c")
        self.assertTrue(r["ok"])
        self.assertEqual(r["profile"]["email"], "a@b.c")

    def test_pin_and_unpin(self):
        a = self.store.create()["id"]
        self.assertEqual(self.ipc(f"SP_PIN {a} 1015")["profile"]["pinned_port"], 1015)
        self.assertIsNone(self.ipc(f"SP_UNPIN {a}")["profile"]["pinned_port"])

    def test_pin_refusal_keeps_the_error_code(self):
        a = self.store.create()["id"]
        r = self.ipc(f"SP_PIN {a} 9999")
        self.assertEqual((r["ok"], r["error"], r["detail"]), (False, "node_not_found", "9999"))

    def test_unpin_of_a_running_set(self):
        a = self.pinned()
        self.running = ["claude.exe"]
        self.assertEqual(self.ipc(f"SP_UNPIN {a}"),
                         {"ok": False, "error": "set is running", "processes": ["claude.exe"]})
        self.assertEqual(self.ipc(f"SP_DELETE {a}")["error"], "set is running")

    def test_name_is_url_quoted_and_order(self):
        a, b = self.store.create()["id"], self.store.create()["id"]
        self.assertEqual(self.ipc(f"SP_SET_NAME {a} My%20name")["profile"]["name"], "My name")
        self.assertEqual(self.ipc(f"SP_SET_ORDER {b},{a}"), {"ok": True})
        d = self.data()
        self.assertLess(sp.get(d, b)["dnd_pos"], sp.get(d, a)["dnd_pos"])

    def test_delete_answers_cleaning(self):
        a = self.store.create()["id"]
        self.assertEqual(self.ipc(f"SP_DELETE {a}"), {"ok": True, "id": a, "state": "cleaning",
                                                      "backup_root": str(profile_tails.BACKUP_ROOT)})
        self.assertEqual(self.tails_calls, [(a, True)])

    def test_delete_of_a_pinned_profile_is_refused(self):
        a = self.pinned()
        r = self.ipc(f"SP_DELETE {a}")
        self.assertFalse(r["ok"])
        self.assertEqual(self.tails_calls, [])

    def test_changes_are_read_only_on_a_broken_file(self):
        a = self.store.create()["id"]
        self.path.write_text("{broken", encoding="utf-8")
        r = self.ipc(f"SP_SET_NAME {a} x")
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"].startswith("read-only: "))

    def test_check_ip_goes_to_the_host_by_the_pinned_port(self):
        a = self.pinned()
        self.assertEqual(self.ipc(f"SP_CHECK_IP {a}"), {"ok": True})
        self.assertEqual(self.ipc(f"SP_CHECK_IP_BRIDGE {a}"), {"ok": True})
        self.assertEqual(self.host.checks, [(1015, False), (1015, True)])

    def test_check_ip_refusals(self):
        a = self.pinned()
        b = self.store.create()["id"]
        self.assertEqual(self.ipc(f"SP_CHECK_IP {b}"), {"ok": False, "error": "no pinned node"})
        self.assertEqual(self.ipc("SP_CHECK_IP 99"), {"ok": False, "error": "no pinned node"})
        self.host.check_reply = {"ok": False, "error": "no such node"}
        self.assertEqual(self.ipc(f"SP_CHECK_IP {a}"), {"ok": False, "error": "no pinned node"})
        self.host.check_reply = {"ok": False, "error": "node stopped"}
        self.assertEqual(self.ipc(f"SP_CHECK_IP {a}")["error"], "node stopped")
        self.host.check_reply = None
        self.assertFalse(self.ipc(f"SP_CHECK_IP {a}")["ok"])


class PortOfProfileTest(unittest.TestCase):
    """Moved from the host's chrome_launch.py (test_chrome_launch before stage 4)."""

    DATA = {"profiles": [{"id": 1, "logical": 1, "pinned_port": 1015}, {"id": 2, "logical": 2, "pinned_port": None}]}

    def test_pinned(self):
        self.assertEqual(sp.port_of_profile(1, self.DATA), 1015)

    def test_not_pinned_is_a_chrome_launch_error(self):
        import chrome_launch
        with self.assertRaises(chrome_launch.ChromeLaunchError):
            sp.port_of_profile(2, self.DATA)

    def test_missing_profile(self):
        with self.assertRaises(sp.SystemProfileError):
            sp.port_of_profile(9, self.DATA)


class TailsTest(Base):
    def test_a_second_check_of_the_same_number_waits(self):
        store = store_mod.Store(self.host, self.path, tails_run=self._tails, spawn=lambda fn, name="": None)
        self.assertTrue(store.tails_check(4))
        self.assertFalse(store.tails_check(4))
        self.assertEqual(store.tails_busy(), {4})

    def test_a_failed_check_never_frees_the_number(self):
        def boom(pid, clean=True):
            raise OSError("disk")
        a = self.store.create()["id"]
        store = store_mod.Store(self.host, self.path, running=lambda pid: [], tails_run=boom,
                                spawn=lambda fn, name="": fn())
        store.delete(a)
        self.assertEqual([r["id"] for r in self.data()["retired"]], [a])
        self.assertEqual(store.tails_busy(), set())

    def test_recheck_all(self):
        a = self.store.create()["id"]
        d = sp.load(self.path)
        sp.lock_id(d, 7, "stuck", [{"kind": "dir", "path": "x", "side": "windows", "note": ""}])
        sp.save(d, self.path)
        self.assertEqual(self.store.tails_recheck_all(), [7])
        self.assertEqual(self.tails_calls, [(7, True)])
        self.assertEqual(a, 1)


if __name__ == "__main__":
    unittest.main()
