"""claude_accounts is the old name of vendor_c_accounts: same functions, SystemProfile-based numbers."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import claude_accounts
import vendor_c_accounts


class TestCompatibilityLayer(unittest.TestCase):
    def test_same_functions(self):
        for name in ("get_default_account_num", "get_vendor_c_account_for_port", "sync_claude_account",
                     "parse_claude_config", "get_claude_config_candidates"):
            self.assertIs(getattr(claude_accounts, name), getattr(vendor_c_accounts, name), name)

    def test_number_is_the_systemprofile_id_or_0(self):
        with mock.patch.object(vendor_c_accounts, "get_system_profile", return_value={"id": 4}):
            self.assertEqual(claude_accounts.get_default_account_num("1018"), 4)
        with mock.patch.object(vendor_c_accounts, "get_system_profile", return_value=None):
            self.assertEqual(claude_accounts.get_default_account_num("1081", {"claude_account_num": 3}), 0)


if __name__ == "__main__":
    unittest.main()
