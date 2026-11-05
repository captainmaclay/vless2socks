"""Mods' files in the backups (backup_manager.py, MODS_STAGE4_PLAN.md 5.A step 4): a new archive carries what the
installed mods list and names it in its manifest; an OLD archive (made before the mods) still gives back
system_profiles.json and the tails log; nothing leaves ROOT_DIR. Everything lives in a temp folder."""

import io
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import tests  # noqa: F401  - temp data files
import backup_manager as bm
import mod_host

MOD_FILES = ["logs/profile_tails.log", "system_profiles.json"]


def _encrypted(plain: bytes, password: str) -> bytes:
    """The .hbak format of export_encrypted_backup around any zip bytes (an old archive, a forged one)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, nonce = os.urandom(bm.SALT_SIZE), os.urandom(bm.NONCE_SIZE)
    key = bm.derive_key(password, salt)
    return bm.MAGIC_HEADER + salt + nonce + AESGCM(key).encrypt(nonce, plain, bm.MAGIC_HEADER)


def _zip(files: dict, manifest: dict | None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
        if manifest is not None:
            zf.writestr("manifest.json", json.dumps(manifest))
    return buf.getvalue()


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_backup_mods_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "app"
        self.root.mkdir()
        for name, value in (("ROOT_DIR", self.root), ("ENV_FILE", self.root / ".env"),
                            ("SETTINGS_FILE", self.root / "settings.json"),
                            ("INSTANCES_FILE", self.root / "instances.json"),
                            ("CONFIG_FILE", self.root / "config.json"),
                            ("IP_HISTORY_FILE", self.root / "ip_history.json")):
            p = mock.patch.object(bm, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.listed = mock.patch.object(mod_host, "backup_files", return_value=list(MOD_FILES))
        self.listed.start()
        self.addCleanup(self.listed.stop)

    def restore(self, plain: bytes) -> None:
        path = self.tmp / "x.hbak"
        path.write_bytes(_encrypted(plain, "pw"))
        bm.restore_encrypted_backup(path, "pw")


class Create(_Base):
    def archive(self, **kw):
        return zipfile.ZipFile(io.BytesIO(bm.create_backup_archive(**kw)))

    def test_mod_files_are_packed_and_listed(self):
        (self.root / "system_profiles.json").write_text('{"p": 1}', encoding="utf-8")
        (self.root / "logs").mkdir()
        (self.root / "logs" / "profile_tails.log").write_text("tail", encoding="utf-8")
        with self.archive() as zf:
            self.assertEqual(zf.read("system_profiles.json"), b'{"p": 1}')
            self.assertEqual(zf.read("logs/profile_tails.log"), b"tail")
            self.assertEqual(sorted(json.loads(zf.read("manifest.json"))["mod_files"]), MOD_FILES)

    def test_missing_files_are_skipped(self):
        with self.archive() as zf:
            self.assertNotIn("system_profiles.json", zf.namelist())
            self.assertEqual(json.loads(zf.read("manifest.json"))["mod_files"], [])

    def test_no_mod_lists_it_no_file_in_the_archive(self):
        (self.root / "system_profiles.json").write_text("{}", encoding="utf-8")
        with mock.patch.object(mod_host, "backup_files", return_value=[]), self.archive() as zf:
            self.assertNotIn("system_profiles.json", zf.namelist())

    def test_extra_files_replace_the_default(self):
        (self.root / "mine.json").write_text("1", encoding="utf-8")
        (self.root / "system_profiles.json").write_text("{}", encoding="utf-8")
        with self.archive(extra_files=["mine.json"]) as zf:
            self.assertIn("mine.json", zf.namelist())
            self.assertNotIn("system_profiles.json", zf.namelist())

    def test_a_path_leaving_the_root_is_not_packed(self):
        (self.tmp / "secret.txt").write_text("x", encoding="utf-8")
        with self.archive(extra_files=["../secret.txt"]) as zf:
            self.assertEqual(json.loads(zf.read("manifest.json"))["mod_files"], [])


class Restore(_Base):
    def test_round_trip(self):
        (self.root / "system_profiles.json").write_text('{"p": 1}', encoding="utf-8")
        (self.root / "logs").mkdir()
        (self.root / "logs" / "profile_tails.log").write_text("tail", encoding="utf-8")
        path = bm.export_encrypted_backup("pw", dest_dir=self.tmp)
        shutil.rmtree(self.root / "logs")
        (self.root / "system_profiles.json").unlink()
        bm.restore_encrypted_backup(path, "pw")
        self.assertEqual((self.root / "system_profiles.json").read_text(encoding="utf-8"), '{"p": 1}')
        self.assertEqual((self.root / "logs" / "profile_tails.log").read_text(encoding="utf-8"), "tail")

    def test_old_archive_without_mod_files_is_restored(self):
        self.restore(_zip({"system_profiles.json": '{"old": 1}', "logs/profile_tails.log": "old tail"},
                          {"version": "1.0", "app": "vless2socks"}))
        self.assertEqual((self.root / "system_profiles.json").read_text(encoding="utf-8"), '{"old": 1}')
        self.assertEqual((self.root / "logs" / "profile_tails.log").read_text(encoding="utf-8"), "old tail")

    def test_old_archive_without_any_manifest(self):
        self.restore(_zip({"system_profiles.json": "{}"}, None))
        self.assertTrue((self.root / "system_profiles.json").exists())

    def test_old_archive_file_nobody_lists_stays_out(self):
        with mock.patch.object(mod_host, "backup_files", return_value=[]):
            self.restore(_zip({"system_profiles.json": "{}"}, {"version": "1.0"}))
        self.assertFalse((self.root / "system_profiles.json").exists())

    def test_files_of_a_removed_mod_come_back_by_the_archive_list(self):
        with mock.patch.object(mod_host, "backup_files", return_value=[]):
            self.restore(_zip({"gone/data.json": "1"}, {"mod_files": ["gone/data.json"]}))
        self.assertEqual((self.root / "gone" / "data.json").read_text(encoding="utf-8"), "1")

    def test_zip_slip_is_refused(self):
        names = ["../evil.txt", "a/../../evil.txt", "..\\evil.txt", "C:/evil.txt", str(self.tmp / "evil.txt")]
        self.restore(_zip({n: "x" for n in names}, {"mod_files": names}))
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.name.startswith("evil")], [])
        self.assertFalse((self.root / "evil.txt").exists())

    def test_bad_mod_files_value_does_not_stop_the_restore(self):
        for bad in ("system_profiles.json", 5, [1, None]):
            with self.subTest(bad=bad):
                self.restore(_zip({"system_profiles.json": "{}"}, {"mod_files": bad}))
                self.assertTrue((self.root / "system_profiles.json").exists())
                (self.root / "system_profiles.json").unlink()


if __name__ == "__main__":
    unittest.main()
