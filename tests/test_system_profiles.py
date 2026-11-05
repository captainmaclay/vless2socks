"""SystemProfile model tests (SYSTEM_PROFILE_SPEC.md 3, 4, 5.1, 7): numbers, pinning by port, storage, shortcuts."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import system_profiles as sp
from system_profiles import SystemProfileError


def node(port, system=True):
    return {"listen": f"127.0.0.1:{port}", "system_proxy": system, "name": f"n{port}"}


NODES = [node(1015), node(1016), node(1019), node(1030, system=False)]


class Numbers(unittest.TestCase):
    def test_ids_are_given_once_and_never_reused(self):
        d = sp.empty()
        a, b = sp.create(d), sp.create(d)
        self.assertEqual((a["id"], b["id"]), (1, 2))
        sp.delete(d, 2)
        self.assertEqual(sp.create(d)["id"], 3)

    def test_takeover_of_existing_profile_number(self):
        d = sp.empty()
        p = sp.create(d, pid=5, logical=5)
        self.assertEqual((p["id"], p["logical"], d["next_id"]), (5, 5, 6))
        self.assertEqual(sp.create(d)["id"], 1)      # the smallest free number (SPEC 23), not next_id
        with self.assertRaises(SystemProfileError) as e:
            sp.create(d, pid=5)
        self.assertEqual(e.exception.code, "id_taken")

    def test_logical_default_and_uniqueness(self):
        d = sp.empty()
        sp.create(d, logical=3)
        self.assertEqual(sp.create(d)["logical"], 4)
        with self.assertRaises(SystemProfileError) as e:
            sp.create(d, logical=3)
        self.assertEqual(e.exception.code, "logical_taken")

    def test_logical_swap_reports_both_changes(self):
        d = sp.empty()
        sp.create(d, pid=5, logical=3)
        sp.create(d, pid=1, logical=1)
        self.assertEqual(sp.set_logical(d, 5, 1), {5: (3, 1), 1: (1, 3)})
        self.assertEqual([p["id"] for p in sp.ordered(d)], [5, 1])
        self.assertEqual(sp.set_logical(d, 5, 1), {})
        self.assertEqual(sp.set_logical(d, 5, 7), {5: (1, 7)})

    def test_bad_logical(self):
        d = sp.empty()
        sp.create(d)
        with self.assertRaises(SystemProfileError):
            sp.set_logical(d, 1, 0)


class ServiceNameAndPort(unittest.TestCase):
    """profile_sid / port_of_profile moved here from the host's service_names.py / chrome_launch.py (stage 4)."""

    def test_profile_sid(self):
        self.assertEqual(sp.profile_sid({"id": 3}), "Profile-3")
        self.assertTrue(sp.profile_sid({"id": "7"}).startswith(sp.PROFILE_PREFIX))

    def test_port_of_profile_is_read_from_profiles(self):
        import chrome_launch
        d = sp.empty()
        sp.create(d)
        sp.create(d)
        sp.get(d, 1)["pinned_port"] = 1015
        self.assertEqual(sp.port_of_profile(1, d), 1015)
        with self.assertRaises(chrome_launch.ChromeLaunchError):
            sp.port_of_profile(2, d)
        with self.assertRaises(SystemProfileError):
            sp.port_of_profile(9, d)


class Pinning(unittest.TestCase):
    def setUp(self):
        self.d = sp.empty()
        self.a = sp.create(self.d)
        self.b = sp.create(self.d)

    def code(self, fn, *args):
        with self.assertRaises(SystemProfileError) as e:
            fn(*args)
        return e.exception.code

    def test_pin_by_port(self):
        sp.pin(self.d, 1, 1019, NODES)
        self.assertEqual(sp.profile_for_port(self.d, 1019)["id"], 1)
        self.assertIsNone(sp.profile_for_port(self.d, 1015))

    def test_only_system_proxy_existing_unique_node(self):
        self.assertEqual(self.code(sp.pin, self.d, 1, 1030, NODES), "not_system_proxy")
        self.assertEqual(self.code(sp.pin, self.d, 1, 1099, NODES), "node_not_found")
        self.assertEqual(self.code(sp.pin, self.d, 1, 1015, NODES + [node(1015)]), "node_ambiguous")

    def test_one_node_one_profile(self):
        sp.pin(self.d, 1, 1019, NODES)
        self.assertEqual(self.code(sp.pin, self.d, 2, 1019, NODES), "node_taken")

    def test_pinning_is_permanent_until_unpinned(self):
        sp.pin(self.d, 1, 1019, NODES)
        self.assertEqual(self.code(sp.pin, self.d, 1, 1015, NODES), "already_pinned")
        self.assertEqual(sp.unpin(self.d, 1), 1019)
        sp.pin(self.d, 1, 1015, NODES)
        self.assertEqual(self.a["pinned_port"], 1015)

    def test_pinned_profile_cannot_be_deleted(self):
        sp.pin(self.d, 1, 1019, NODES)
        self.assertEqual(self.code(sp.delete, self.d, 1), "pinned")


class Fields(unittest.TestCase):
    def test_email_manual_wins_and_empty_restores(self):
        d = sp.empty()
        sp.create(d)
        sp.set_email(d, 1, "auto@example.com")
        sp.set_email_manual(d, 1, "label")
        self.assertEqual(sp.shown_email(sp.get(d, 1)), "label")
        sp.set_email_manual(d, 1, "")
        self.assertEqual(sp.shown_email(sp.get(d, 1)), "auto@example.com")

    def test_manual_ip(self):
        d = sp.empty()
        sp.create(d)
        sp.set_manual_ip(d, 1, " 185.13.159.159 ")
        self.assertEqual(sp.get(d, 1)["manual_ip"], "185.13.159.159")
        sp.set_manual_ip(d, 1, "2001:DB8::1")
        self.assertEqual(sp.get(d, 1)["manual_ip"], "2001:db8::1")
        with self.assertRaises(SystemProfileError):
            sp.set_manual_ip(d, 1, "999.1.1.1")
        sp.set_manual_ip(d, 1, "")
        self.assertEqual(sp.get(d, 1)["manual_ip"], "")


class Storage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "system_profiles.json"

    def test_missing_file_is_empty_store(self):
        self.assertEqual(sp.load(self.path), sp.empty())

    def test_round_trip_leaves_no_temp_files(self):
        d = sp.empty()
        sp.create(d, pid=4, logical=2, name="Work")
        sp.pin(d, 4, 1015, NODES)
        sp.save(d, self.path)
        self.assertEqual(sp.load(self.path), d)
        self.assertEqual([f.name for f in Path(self.tmp.name).iterdir()], ["system_profiles.json"])

    def test_broken_file_is_an_error_not_a_reset(self):
        self.path.write_text('{"profiles": 5}', encoding="utf-8")
        with self.assertRaises(SystemProfileError):
            sp.load(self.path)
        self.path.write_text("not json", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            sp.load(self.path)

    def test_validate(self):
        d = sp.empty()
        sp.create(d)
        sp.create(d)
        self.assertEqual(sp.validate(d, NODES), [])
        d["profiles"][1]["logical"] = 1
        d["profiles"][0]["pinned_port"] = 1030
        d["profiles"][1]["pinned_port"] = 1099
        d["next_id"] = 1
        problems = " ".join(sp.validate(d, NODES))
        for code in ("duplicate_logical", "next_id_too_low", "not_system_proxy", "node_not_found"):
            self.assertIn(code, problems)


class Shortcuts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dirs = [Path(self.tmp.name) / "Desktop", Path(self.tmp.name) / "ink"]
        for d in self.dirs:
            d.mkdir()

    def make(self, *names):
        for d in self.dirs:
            for n in names:
                (d / n).write_text(n, encoding="utf-8")

    def names(self, d):
        return sorted(f.name for f in d.iterdir())

    def test_name_format(self):
        # {L}_CLI / {L}_GUI / {L}_WSL_CLI, L without braces (user's naming, 02.11.2026)
        self.assertEqual(sp.shortcut_name("cli", 3, 5), "3_CLI.lnk")
        self.assertEqual(sp.shortcut_name("gui", 1, 5), "1_GUI.lnk")
        self.assertEqual(sp.shortcut_name("wslcli", 2, 5), "2_WSL_CLI.lnk")

    def test_rename_keeps_kind_and_ignores_other_files(self):
        self.make("3_CLI.lnk", "3_GUI.lnk", "3_WSL_CLI.lnk", "CLI_1019.lnk", "Chrome Socket 1019.lnk")
        moved = sp.rename_shortcuts({5: (3, 1)}, self.dirs)
        self.assertEqual(len(moved), 6)
        for d in self.dirs:
            self.assertEqual(self.names(d), ["1_CLI.lnk", "1_GUI.lnk", "1_WSL_CLI.lnk", "CLI_1019.lnk", "Chrome Socket 1019.lnk"])
            self.assertEqual((d / "1_CLI.lnk").read_text(encoding="utf-8"), "3_CLI.lnk")

    def test_swap_does_not_collide(self):
        self.make("1_CLI.lnk", "3_CLI.lnk")
        sp.rename_shortcuts({5: (3, 1), 1: (1, 3)}, self.dirs)
        for d in self.dirs:
            self.assertEqual(self.names(d), ["1_CLI.lnk", "3_CLI.lnk"])
            self.assertEqual((d / "1_CLI.lnk").read_text(encoding="utf-8"), "3_CLI.lnk")    # profile 5's
            self.assertEqual((d / "3_CLI.lnk").read_text(encoding="utf-8"), "1_CLI.lnk")    # profile 1's

    def test_failure_rolls_everything_back(self):
        self.make("3_CLI.lnk", "3_GUI.lnk")
        (self.dirs[1] / "1_GUI.lnk").write_text("foreign", encoding="utf-8")   # target already taken
        before = [self.names(d) for d in self.dirs]
        with self.assertRaises(SystemProfileError) as e:
            sp.rename_shortcuts({5: (3, 1)}, self.dirs)
        self.assertEqual(e.exception.code, "shortcut_rename")
        self.assertEqual([self.names(d) for d in self.dirs], before)
        self.assertEqual((self.dirs[1] / "1_GUI.lnk").read_text(encoding="utf-8"), "foreign")

    def test_missing_folder_is_skipped(self):
        self.make("3_CLI.lnk")
        sp.rename_shortcuts({5: (3, 2)}, self.dirs + [Path(self.tmp.name) / "absent"])
        self.assertIn("2_CLI.lnk", self.names(self.dirs[0]))

class RepinPrompt(unittest.TestCase):
    def test_every_placeholder_of_the_real_template_is_filled(self):
        p = {"id": 5, "logical": 1, "name": "", "pinned_port": 1019, "email": "", "email_manual": "", "manual_ip": ""}
        text = sp.render_repin_prompt(sp.repin_values(p, "SystemProxy5 (порт 1019)"))
        self.assertNotIn("{{", text)
        self.assertNotIn("<!--", text)                                   # the template's comment stays out
        self.assertTrue(text.startswith("Смени закреплённый SystemProxy"))

    def test_every_placeholder_of_the_install_template_is_filled(self):
        p = {"id": 5, "logical": 1, "name": "", "pinned_port": 1019, "email": "", "email_manual": "", "manual_ip": ""}
        text = sp.render_install_prompt(sp.install_values(p, 'Proxy-19 "SystemProxy5" (порт 1019)'))
        self.assertNotIn("{{", text)
        self.assertNotIn("<!--", text)
        self.assertTrue(text.startswith("Установи набор Vendor C"))
        self.assertIn("Закреплённый SystemProxy: Proxy-19", text)
        self.assertLess(len(text.splitlines()), 25)                      # compact

    def test_install_values_need_a_pinned_profile(self):
        p = {"id": 6, "logical": 2, "name": "", "pinned_port": None, "email": "", "email_manual": "", "manual_ip": ""}
        with self.assertRaises(sp.SystemProfileError):
            sp.install_values(p, "")

    def test_unknown_placeholder_is_an_error(self):
        with self.assertRaises(sp.SystemProfileError):
            sp.render_repin_prompt({}, "x {{NOPE}}")


if __name__ == "__main__":
    unittest.main()
