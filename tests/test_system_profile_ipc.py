"""SystemProfile IPC (SYSTEM_PROFILE_SPEC.md 10): commands with arguments reach on_command as sent, long
replies are read whole, the GUI applies them on its own thread and owns system_profiles.json."""

import json
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import system_profiles as sp
from tests.test_system_profile_gui import _Base
from vless2socks.ipc_server import SingleInstanceIpcServer, send_ipc_command, send_ipc_request


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server(unittest.TestCase):
    def test_arguments_keep_their_case_and_long_reply_is_read_whole(self):
        calls = []
        big = json.dumps({"ok": True, "pad": "x" * 5000})

        def on_command(name, args):
            calls.append((name, args))
            return big

        port = _free_port()
        server = SingleInstanceIpcServer(port=port, on_command=on_command)
        self.assertTrue(server.start())
        self.addCleanup(server.stop)
        self.assertEqual(send_ipc_request("sp_set_email 5 Five@Example.com", port=port), big)
        self.assertEqual(calls, [("SP_SET_EMAIL", ["5", "Five@Example.com"])])
        self.assertEqual(send_ipc_command("PING", port=port), "PONG")
        self.assertEqual(send_ipc_command("SHOW", port=port), "OK")

    def test_without_handler_the_reply_says_so(self):
        port = _free_port()
        server = SingleInstanceIpcServer(port=port)
        server.start()
        self.addCleanup(server.stop)
        self.assertFalse(json.loads(send_ipc_request("GET_SYSTEM_PROFILES", port=port))["ok"])

    def test_no_instance(self):
        self.assertIsNone(send_ipc_request("GET_SYSTEM_PROFILES", port=_free_port(), timeout=1))


class GuiCommands(_Base):
    def setUp(self):
        super().setUp()
        self.node = self.add_proxy(1019, "SystemProxy5")
        self.add_proxy(1081, "plain", system=False)
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, self.nodes())
        sp.create(d, pid=6, logical=2)
        sp.save(d)
        self.app.system_profiles_data = sp.load()

    def command(self, name, *args):
        """_ipc_on_command as the IPC thread calls it, with the GUI thread pumping meanwhile."""
        box = {}
        worker = threading.Thread(target=lambda: box.setdefault("r", self.app._ipc_on_command(name, list(args))))
        worker.start()
        while worker.is_alive():
            while self.app.from_threads:                     # the test root queues after() from threads
                func, fargs = self.app.from_threads.pop(0)
                func(*fargs)
            self.app.update()
            worker.join(0.01)
        return json.loads(box["r"])

    def test_outside_write_is_picked_up_without_restart(self):
        """03.11.2026: a pin written into system_profiles.json by an agent / the Пульт (not over IPC) shows
        up live: the file watcher and the ⟳ button re-read it; the GUI's own saves cause no reload."""
        self.app._sp_file_stamp = self.app._sp_stamp()
        self.assertFalse(self.app._sp_reload_from_disk())              # nothing changed
        d = sp.load()
        sp.set_email(d, 6, "six@example.com")
        sp.save(d)                                                      # written outside the GUI
        with mock.patch.object(self.app, "_sp_refresh_views") as redraw:
            self.assertTrue(self.app._sp_reload_from_disk())
            redraw.assert_called_once()
        self.assertEqual(sp.get(self.app.system_profiles_data, 6)["email"], "six@example.com")
        self.assertTrue(self.command("SP_SET_EMAIL", "5", "five@example.com")["ok"])   # the GUI's own save
        with mock.patch.object(self.app, "_sp_refresh_views") as redraw:
            self.assertFalse(self.app._sp_reload_from_disk())
            redraw.assert_not_called()
            self.app.manual_refresh_ui()                                # ⟳ always redraws
            redraw.assert_called_once()
        gui.system_profiles.STORE_FILE.write_text("{broken", encoding="utf-8")   # caught mid-write
        self.assertFalse(self.app._sp_reload_from_disk())
        self.assertEqual(sp.get(self.app.system_profiles_data, 6)["email"], "six@example.com")

    def test_get_system_profiles(self):
        self.node.geo_info["ip"] = "185.13.159.159"
        r = self.command("GET_SYSTEM_PROFILES")
        self.assertTrue(r["ok"])
        self.assertEqual([(p["id"], p["pinned_port"]) for p in r["profiles"]], [(5, 1019), (6, None)])
        self.assertEqual(r["profiles"][0]["node"]["ip"], "185.13.159.159")
        self.assertIsNone(r["profiles"][1]["node"])

    def test_set_email_updates_gui_and_file(self):
        r = self.command("SP_SET_EMAIL", "5", "Five@Example.com")
        self.assertTrue(r["ok"])
        self.assertEqual(sp.get(sp.load(), 5)["email"], "Five@Example.com")
        self.assertEqual(sp.get(self.app.system_profiles_data, 5)["email"], "Five@Example.com")
        self.assertTrue(self.command("SP_SET_EMAIL", "5")["ok"])            # signed out
        self.assertEqual(sp.get(sp.load(), 5)["email"], "")

    def test_pin_checks_like_the_gui(self):
        self.assertEqual(self.command("SP_PIN", "6", "1081")["error"], "not_system_proxy")
        self.assertEqual(self.command("SP_PIN", "6", "1019")["error"], "node_taken")
        self.assertEqual(self.command("SP_PIN", "5", "1019")["error"], "already_pinned")
        self.assertFalse(self.command("SP_PIN", "x")["ok"])

    def test_unpin_refused_while_the_set_runs(self):
        with mock.patch.object(sp, "running_set_processes", return_value=["WSL: claude-gui-5"]):
            r = self.command("SP_UNPIN", "5")
        self.assertEqual((r["ok"], r["processes"]), (False, ["WSL: claude-gui-5"]))
        self.assertEqual(sp.get(sp.load(), 5)["pinned_port"], 1019)
        with mock.patch.object(sp, "running_set_processes", return_value=[]):
            self.assertTrue(self.command("SP_UNPIN", "5")["ok"])
        self.assertIsNone(sp.get(sp.load(), 5)["pinned_port"])

    def test_refresh_no_longer_writes_vendor_fields_into_nodes(self):
        before = dict(self.node.cfg)
        self.app._ipc_on_refresh()
        self.app.update()
        self.assertEqual(self.node.cfg, before)


if __name__ == "__main__":
    unittest.main()
