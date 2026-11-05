"""IP history of the proxies (ip_history.py, SYSTEM_PROFILE_SPEC.md 16): store, 60-day retention,
stable days, backups, the Overview / proxy tab display and "Check IP" from the right-click menus."""

import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import backup_manager
import gui
import ip_history
import system_profiles as sp
from tests import helpers
from tests.gui_base import _Base

DAY = ip_history.DAY
T0 = 1_790_000_000.0


class _Store(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_iphist_"))
        self.p = mock.patch.object(ip_history, "STORE_FILE", self.tmp / "ip_history.json")
        self.p.start()
        ip_history.reload()

    def tearDown(self):
        self.p.stop()
        ip_history.reload()
        shutil.rmtree(self.tmp, ignore_errors=True)


class StoreTest(_Store):
    def test_same_results_merge_and_new_ip_restarts_stable_days(self):
        ip_history.record(1019, True, "1.1.1.1", "Germany", "DE", now=T0)
        ip_history.record(1019, True, "1.1.1.1", "Germany", "DE", now=T0 + 3 * DAY)
        ip_history.record(1019, False, error="timeout", now=T0 + 3 * DAY + 60)   # a failure keeps the run
        e = ip_history.record(1019, True, "1.1.1.1", now=T0 + 5 * DAY)
        self.assertEqual(ip_history.stable_days(e), 5)
        self.assertEqual([(r["ok"], r["n"]) for r in e["records"]], [(True, 2), (False, 1), (True, 1)])
        e = ip_history.record(1019, True, "2.2.2.2", now=T0 + 6 * DAY)
        self.assertEqual((e["last_ip"], ip_history.stable_days(e)), ("2.2.2.2", 0))
        self.assertEqual(e["last_ok_at"], T0 + 6 * DAY)

    def test_failure_keeps_last_confirmed_ip(self):
        ip_history.record(1019, True, "1.1.1.1", now=T0)
        e = ip_history.record(1019, False, error="no answer", now=T0 + 100)
        self.assertEqual((e["last_ip"], e["last_ok_at"]), ("1.1.1.1", T0))

    def test_only_60_days_are_kept_and_file_survives_reload(self):
        ip_history.record(1019, True, "1.1.1.1", now=T0)
        ip_history.record(1019, False, error="x", now=T0 + 1)
        ip_history.record(1019, True, "2.2.2.2", now=T0 + 61 * DAY)
        ip_history.reload()
        self.assertEqual([r.get("ip") for r in ip_history.history(1019, now=T0 + 61 * DAY)], ["2.2.2.2"])
        self.assertEqual(json.loads((self.tmp / "ip_history.json").read_text("utf-8"))["version"], 1)

    def test_broken_file_is_an_empty_history(self):
        (self.tmp / "ip_history.json").write_text("{broken", "utf-8")
        ip_history.reload()
        self.assertEqual(ip_history.entry(1019), {})


class BackupTest(_Store):
    def test_history_goes_into_backup_and_comes_back(self):
        ip_history.record(1019, True, "1.1.1.1", now=T0)
        with mock.patch.object(backup_manager, "IP_HISTORY_FILE", self.tmp / "ip_history.json"):
            data = backup_manager.create_backup_archive()
        self.assertIn("ip_history.json", zipfile.ZipFile(io.BytesIO(data)).namelist())
        # restore path: export, lose the file, restore
        with mock.patch.object(backup_manager, "ROOT_DIR", self.tmp), \
             mock.patch.object(backup_manager, "IP_HISTORY_FILE", self.tmp / "ip_history.json"), \
             mock.patch.object(backup_manager, "INSTANCES_FILE", self.tmp / "instances.json"), \
             mock.patch.object(backup_manager, "load_backup_password", return_value="pw"):
            path = backup_manager.export_encrypted_backup("pw", dest_dir=self.tmp)
            (self.tmp / "ip_history.json").unlink()
            ip_history.reload()
            self.assertEqual(ip_history.entry(1019), {})
            backup_manager.restore_encrypted_backup(path, "pw")
        self.assertEqual(ip_history.entry(1019)["last_ip"], "1.1.1.1")


class SettingsInBackupTest(_Store):
    def test_settings_profiles_and_history_all_go_into_the_backup(self):
        """MODULES.md rule: every setting travels with backups (settings.json flags, instances.json,
        system_profiles.json, ip_history.json)."""
        (self.tmp / "settings.json").write_text('{"sp_pin_top": false, "workspaces": []}', "utf-8")
        (self.tmp / "system_profiles.json").write_text('{"version": 1, "profiles": []}', "utf-8")
        ip_history.record(1019, True, "1.1.1.1", now=T0)
        with mock.patch.object(backup_manager, "SETTINGS_FILE", self.tmp / "settings.json"), \
             mock.patch.object(backup_manager, "ROOT_DIR", self.tmp), \
             mock.patch.object(backup_manager, "IP_HISTORY_FILE", self.tmp / "ip_history.json"):
            names = zipfile.ZipFile(io.BytesIO(backup_manager.create_backup_archive())).namelist()
        for name in ("settings.json", "system_profiles.json", "ip_history.json"):
            self.assertIn(name, names)


class GuiTest(_Base):
    def setUp(self):
        super().setUp()
        self.hp = mock.patch.object(ip_history, "STORE_FILE", self.tmp / "ip_history.json")
        self.hp.start()
        ip_history.reload()
        self.node = self.add_proxy(1019, "SystemProxy5")

    def tearDown(self):
        self.hp.stop()
        ip_history.reload()
        super().tearDown()

    def test_last_confirmed_ip_date_days_and_gray_globe_before_a_check(self):
        ip_history.record(1019, True, "185.13.159.159", "Germany", "DE", now=T0)
        ip_history.record(1019, True, "185.13.159.159", "Germany", "DE", now=T0 + 4 * DAY)
        self.node.running = True
        model = self.app._card_model(self.node, 0, None)
        self.assertIn("185.13.159.159", model.geo)
        self.assertIn(gui.t("ip_stable_days", n=4), model.geo)
        self.assertEqual(model.globe, gui.C["muted"])                      # not checked in this run

    def test_check_in_this_run_turns_globe_green_and_is_recorded(self):
        self.node.running = True
        self.node._record_ip_check({"verified": True, "ip": "5.5.5.5", "country": "Germany", "flag": "DE"})
        self.node.geo_info.update(verified=True, ip="5.5.5.5", country="Germany")
        self.assertEqual(self.app._card_model(self.node, 0, None).globe, gui.C["green"])
        self.assertEqual(ip_history.entry(1019)["last_ip"], "5.5.5.5")
        # failure: recorded, IP stays the last confirmed one
        self.node._record_ip_check({"verified": False, "ip": "", "error": "timeout"})
        self.assertEqual(self.node.ip_view()["ip"], "5.5.5.5")
        self.assertFalse(ip_history.entry(1019)["records"][-1]["ok"])
        # a new run (stop) makes the globe gray again
        self.node.running = False
        self.assertEqual(self.app._globe_color(self.node), gui.C["muted"])

    def test_profile_card_shows_the_node_ip_and_globe(self):
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, self.nodes())
        helpers.push_cards(self.app, d)
        ip_history.record(1019, True, "185.13.159.159", "Germany", "DE", now=T0)
        self.app.refresh_overview()
        self.app.update_idletasks()
        model = self.app._mod_card_models_for(self.node)[0]
        self.assertIn("185.13.159.159", model.geo)
        self.assertEqual(model.globe, gui.C["muted"])

    def test_click_on_the_geo_line_copies_the_ip(self):
        ip_history.record(1019, True, "185.13.159.159", "Germany", "DE", now=T0)
        model = self.app._card_model(self.node, 0, None)
        self.assertIsNotNone(model.on_geo_click)
        view = self.app.overview_view
        with mock.patch.object(view, "_current_width", return_value=1400):   # wide enough for the geo line
            view.render([model])
        self.app.update_idletasks()
        cv = self.app.overview_view.canvas
        # the geo line by its tag (its text may be cut short on a narrow canvas)
        tag = [tg for i in cv.find_all() for tg in cv.gettags(i) if tg.endswith("geo")][0]
        with mock.patch.object(self.app, "clipboard_append") as clip, mock.patch.object(self.app, "clipboard_clear"):
            self.app.overview_view.rows[0].on_geo_click()           # what the click binding calls
        clip.assert_called_once_with("185.13.159.159")
        with mock.patch.object(self.app, "clipboard_append"), mock.patch.object(self.app, "clipboard_clear"):
            self.assertEqual(self.app.copy_proxy_ip(self.node), "185.13.159.159")
        clip.assert_called_once_with("185.13.159.159")
        self.assertIn("<Button-1>", cv.tag_bind(tag))
        # nothing confirmed yet: the line is not clickable
        other = self.add_proxy(1180, "other", system=False)
        self.assertIsNone(self.app._card_model(other, 1, None).on_geo_click)

    def test_history_dialog_lists_records(self):
        ip_history.record(1019, True, "1.1.1.1", "Germany", now=T0)
        ip_history.record(1019, False, error="timeout", now=T0 + 60)
        dlg = gui.IpHistoryDialog(self.app, self.node, show=False)
        try:
            self.assertEqual([r[3] for r in dlg.rows], ["✗", "✓"])          # newest first
            self.assertEqual(dlg.rows[1][4], "1.1.1.1")
        finally:
            dlg.destroy()

    def _menu_index(self, menu, label):
        return next(i for i in range(menu.index("end") + 1)
                    if menu.type(i) != "separator" and menu.entrycget(i, "label") == label)

    def test_check_ip_from_card_menu_profile_menu_and_selection(self):
        other = self.add_proxy(1180, "other", system=False)
        self.node.running = True
        with mock.patch.object(gui.ProxyInstance, "check_geo_now") as check, \
             mock.patch.object(gui.tk.Menu, "tk_popup", lambda *a, **k: None):
            self.app._open_card_context_menu(self.node, 0, 0)
            menu = self.app._card_context_menu
            menu.invoke(self._menu_index(menu, f"🌐 {gui.t('ctx_check_ip')}"))
            self.assertEqual(check.call_count, 1)
            self.assertEqual(self.app._check_ip_many([self.node, other]), 1)     # stopped one skipped
            self.assertEqual(check.call_count, 2)
        d = sp.empty()                                     # the profile menu is the mod's: NODE_CHECK_IP of its port
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, self.nodes())
        sp.save(d)
        dlg = self.dialogs()
        menu = dlg._context_menu(5, self.node_list(), 0, 0)
        menu.invoke(self._menu_index(menu, f"🌐 {gui.t('sp_ctx_check_ip', port=1019)}"))
        dlg.host.node_check_ip.assert_called_once_with(1019, False)


if __name__ == "__main__":
    unittest.main()
