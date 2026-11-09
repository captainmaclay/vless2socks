"""Favorites in the backups (decision of the user 09.11.2026): the sets ("Избранное") live in settings.json ->
"chains" -> "sets" and a hop keeps its favorites in "sets" / "set"; backup_manager packs and restores settings.json
whole, so they go into the archive and come back, and chains_model.load reads them right after the restore (the
settings_manager cache follows the file). Everything lives in a temp folder; the user's files are never touched."""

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
import chains_model as cm
import mod_host
import settings_manager

NODES = [{"sid": "Proxy-1", "name": "VLESS DE", "port": 1262, "proto": "vless", "running": True},
         {"sid": "Proxy-2", "name": "VLESS FI", "port": 1263, "proto": "vless", "running": False},
         {"sid": "Proxy-240", "name": "wg-NL", "port": 1310, "proto": "wireguard", "running": True},
         {"sid": "Proxy-5", "name": "AWG", "port": 1320, "proto": "amneziawg", "running": False}]


def _chains() -> dict:
    d = cm.empty()
    v = cm.new_set(d, "Discord VLESS", "vless", ["Proxy-1", "Proxy-2"])
    x = cm.new_set(d, "Выходы", "wireguard", ["Proxy-240", "Proxy-5"], types=["wireguard", "amneziawg"])
    c = cm.new_chain(d, [cm.hop("proxy", "Proxy-1"), cm.hop("proxy", "Proxy-240")], name="Discord", nodes=NODES)
    cm.bind_sets(d, c, 0, [v["id"], "all:vless"], NODES)
    cm.set_hop_reserve(c, 1, True, NODES)
    cm.bind_sets(d, c, 1, [x["id"], "all:wireguard"], NODES)
    return cm.normalize(d)


class BackupChainsSetsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_backup_sets_"))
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
        for p in (mock.patch.object(settings_manager, "SETTINGS_FILE", self.root / "settings.json"),
                  mock.patch.object(settings_manager, "_cache", None),
                  mock.patch.object(mod_host, "backup_files", return_value=[])):
            p.start()
            self.addCleanup(p.stop)
        self.chains = _chains()
        self.write_settings({"language": "ru", "chains": self.chains})

    def write_settings(self, cfg: dict) -> None:
        (self.root / "settings.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    def settings(self) -> dict:
        return json.loads((self.root / "settings.json").read_text(encoding="utf-8"))

    def hbak(self, plain: bytes) -> Path:
        """The .hbak format of export_encrypted_backup around the archive (no last_backup_time is stored)."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        salt, nonce = os.urandom(bm.SALT_SIZE), os.urandom(bm.NONCE_SIZE)
        path = self.tmp / "sets.hbak"
        path.write_bytes(bm.MAGIC_HEADER + salt + nonce
                         + AESGCM(bm.derive_key("pw", salt)).encrypt(nonce, plain, bm.MAGIC_HEADER))
        return path

    def test_archive_carries_the_sets_and_the_hop_favorites(self):
        with zipfile.ZipFile(io.BytesIO(bm.create_backup_archive())) as zf:
            packed = json.loads(zf.read("settings.json").decode("utf-8"))
        sets_ = packed["chains"]["sets"]
        self.assertEqual([(s["id"], s["name"], s["types"]) for s in sets_],
                         [("set-1", "Discord VLESS", ["vless"]), ("set-2", "Выходы", ["wireguard", "amneziawg"])])
        self.assertEqual(sets_[1]["proxies"], ["Proxy-240", "Proxy-5"])
        h0, h1 = packed["chains"]["chains"][0]["hops"]
        self.assertEqual((h0["sets"], h0["set"]), (["set-1", "all:vless"], "set-1"))
        self.assertEqual((h1["sets"], h1["set"], h1["reserve"]), (["set-2", "all:wireguard"], "set-2", True))
        self.assertEqual(packed["chains"]["set_counter"], 2)

    def test_restore_gives_them_back_and_load_reads_them_at_once(self):
        path = self.hbak(bm.create_backup_archive())
        self.assertEqual(cm.load()["sets"][0]["name"], "Discord VLESS")       # read once: cached
        changed = cm.normalize(self.chains)                                   # the user changed things later
        cm.remove_set(changed, "set-2")
        cm.update_set(changed, "set-1", name="Другое")
        self.write_settings({"language": "ru", "chains": changed})
        self.assertEqual([s["name"] for s in cm.load()["sets"]], ["Другое"])
        bm.restore_encrypted_backup(path, "pw")
        self.assertEqual(self.settings()["chains"], self.chains)               # the file as it was packed
        back = cm.load()                                                       # what the mods read on re-read
        self.assertEqual(back, self.chains)
        self.assertEqual(cm.hop_sets(back["chains"][0]["hops"][1]), ["set-2", "all:wireguard"])
        self.assertEqual(cm.set_union(back, cm.hop_sets(back["chains"][0]["hops"][0]), NODES),
                         ["Proxy-1", "Proxy-2"])
        self.assertFalse(cm.refresh(back, NODES))                              # consistent: nothing to store

    def test_old_archive_with_a_single_set_hop(self):
        """An archive made before several favorites: a hop with only "set" is read as [set]."""
        old = {"version": 1, "counter": 1, "set_counter": 1,
               "sets": [{"id": "set-1", "name": "Old", "type": "vless", "proxies": ["Proxy-1"]}],
               "chains": [{"id": "chain-1", "name": "Old", "hops": [
                   {"kind": "proxy", "ref": "Proxy-1", "set": "set-1", "auto": True, "pool": ["Proxy-1"]}]}]}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("settings.json", json.dumps({"chains": old}))
            zf.writestr("manifest.json", json.dumps({"version": "1.0", "app": "vless2socks"}))
        bm.restore_encrypted_backup(self.hbak(buf.getvalue()), "pw")
        h = cm.load()["chains"][0]["hops"][0]
        self.assertEqual((h["sets"], h["set"]), (["set-1"], "set-1"))


if __name__ == "__main__":
    unittest.main()
