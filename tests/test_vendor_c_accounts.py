"""Vendor C account of a port through SystemProfile (SYSTEM_PROFILE_SPEC.md 9.1): the CLI profile of the
SystemProfile pinned to the port, nothing else; vendor_c_sync stores the email in the SystemProfile."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import system_profiles as sp
import vendor_c_accounts as vca

NODES = [{"listen": "127.0.0.1:1019", "system_proxy": True}, {"listen": "127.0.0.1:1293", "system_proxy": True}]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vca_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for p in (mock.patch.object(sp, "STORE_FILE", self.tmp / "system_profiles.json"),
                  mock.patch.object(sp, "USER_HOME", self.tmp / "home")):
            p.start()
            self.addCleanup(p.stop)
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, NODES)
        sp.create(d, pid=7, logical=2)            # not pinned
        sp.save(d)

    def sign_in(self, pid, email):
        profile = sp.USER_HOME / f".claude-{pid}"
        profile.mkdir(parents=True, exist_ok=True)
        (profile / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": email, "displayName": "N"}}),
                                              encoding="utf-8")


class Resolution(Base):
    def test_port_of_a_pinned_profile(self):
        self.sign_in(5, "five@example.com")
        info = vca.get_vendor_c_account_for_port("1019")          # the GUI passes ports as strings
        self.assertEqual((info["profile_id"], info["account_num"], info["email"], info["logged_in"], info["is_vendor_c"]),
                         (5, 5, "five@example.com", True, True))
        self.assertEqual(vca.get_default_account_num(1019), 5)
        self.assertEqual(vca.get_vendor_c_config_candidates(1019), [str(sp.USER_HOME / ".claude-5" / ".claude.json")])

    def test_signed_out_profile_is_not_signed_in(self):
        info = vca.get_vendor_c_account_for_port(1019, {"vendor_c_email": "old@example.com", "vendor_c_account_num": 1})
        self.assertEqual((info["email"], info["logged_in"]), ("", False))

    def test_port_without_profile_has_no_account_and_no_guess(self):
        self.sign_in(1, "main@example.com")                       # profile 1 exists, but 1015 is not pinned
        for port in (1015, 1293, "", None, "abc"):
            info = vca.get_vendor_c_account_for_port(port, {"claude_account_num": 3})
            self.assertEqual((info["profile_id"], info["email"], info["is_vendor_c"]), (None, "", False), port)
            self.assertEqual(vca.get_default_account_num(port, {"claude_account_num": 3}), 0)
            self.assertEqual(vca.get_vendor_c_config_candidates(port), [])

    def test_broken_store_means_no_account(self):
        sp.STORE_FILE.write_text("{broken", encoding="utf-8")
        self.assertIsNone(vca.get_vendor_c_account_for_port(1019)["profile_id"])

    def test_aliases(self):
        self.assertIs(vca.get_default_profile_num, vca.get_default_account_num)
        self.assertIs(vca.sync_claude_account, vca.sync_vendor_c_account)
        self.assertIs(vca.get_claude_account_for_port, vca.get_vendor_c_account_for_port)


class Sync(Base):
    def test_without_gui_the_file_gets_the_email(self):
        self.sign_in(5, "five@example.com")
        with mock.patch("vless2socks.ipc_server.send_ipc_request", return_value=None):
            info = vca.sync_vendor_c_account(1019)
        self.assertEqual(info["stored"], "file")
        self.assertEqual(sp.get(sp.load(), 5)["email"], "five@example.com")

    def test_with_gui_the_gui_stores_it(self):
        self.sign_in(5, "five@example.com")
        with mock.patch("vless2socks.ipc_server.send_ipc_request", return_value='{"ok": true}') as ipc:
            info = vca.sync_vendor_c_account(1019)
        ipc.assert_called_once_with("SP_SET_EMAIL 5 five@example.com")
        self.assertEqual(info["stored"], "gui")
        self.assertEqual(sp.get(sp.load(), 5)["email"], "")          # the file is the GUI's

    def test_sign_out_clears_the_email(self):
        d = sp.load()
        sp.set_email(d, 5, "five@example.com")
        sp.save(d)
        with mock.patch("vless2socks.ipc_server.send_ipc_request", return_value=None):
            vca.sync_vendor_c_account(1019)
        self.assertEqual(sp.get(sp.load(), 5)["email"], "")

    def test_port_without_profile_writes_nothing(self):
        before = sp.STORE_FILE.read_text(encoding="utf-8")
        with mock.patch("vless2socks.ipc_server.send_ipc_request") as ipc:
            info = vca.sync_vendor_c_account(1293)
        ipc.assert_not_called()
        self.assertEqual((info["profile_id"], info["stored"]), (None, ""))
        self.assertEqual(sp.STORE_FILE.read_text(encoding="utf-8"), before)

    def test_instances_json_is_never_written(self):
        with mock.patch("builtins.open", wraps=open) as opened, \
             mock.patch("vless2socks.ipc_server.send_ipc_request", return_value=None):
            vca.sync_vendor_c_account(1019)
        written = [c.args[0] for c in opened.call_args_list if len(c.args) > 1 and "w" in str(c.args[1])]
        self.assertFalse([w for w in written if os.path.basename(str(w)) == "instances.json"])


class ParseConfig(unittest.TestCase):
    def test_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".claude.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"oauthAccount": {"emailAddress": " a@b.c ", "displayName": "A", "organizationType": "pro"}}, f)
            self.assertEqual(vca.parse_vendor_c_config(path)["email"], "a@b.c")
            self.assertEqual(vca.parse_vendor_c_config(os.path.join(tmp, "none.json")), {})


if __name__ == "__main__":
    unittest.main()
