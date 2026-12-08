"""Comprehensive unit & CLI integration tests for universal mod packages (.v2smod)
and portable Zero-Export settings backups (.v2smodbak / .v2sprof).

Covers BOTH hosts (`vless2socks` and `vless2socksLite`) strictly inside
`tempfile.TemporaryDirectory()` — never touches live user mods, settings,
instances, or running host/mod ports.
"""

from __future__ import annotations

import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import mod_host  # noqa: E402
from vless2socks import mod_package as mp  # noqa: E402

MOD_CLI_PATH = REPO_ROOT / "tools" / "mod_cli.py"
MAIN_PY_PATH = REPO_ROOT / "main.py"
DIST_PKG_DIR = Path(r"C:\proj\vless2socks_mods_pkg\dist")

MOCK_GH_TOKEN = "ghp_" + "abcdefghijklmnopqrstuvwxyz123456"

FORBIDDEN_SECRET_MARKERS = (
    "vless://",
    "amneziawg://",
    "wireguard://",
    "SUPER_SECRET_TOKEN_999",
    "TOP_SECRET_PASSWORD_777",
    "PRIVATE_KEY_BASE64_DATA",
    "PEER_PK_SECRET_VALUE",
    "VAULT_SECRET_BLOB",
    MOCK_GH_TOKEN,
)


def _run_cli(
    args: list[str],
    *,
    via_main: bool = False,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    if via_main:
        cmd = [sys.executable, str(MAIN_PY_PATH), "--mod-cli", *args]
    else:
        cmd = [sys.executable, str(MOD_CLI_PATH), *args]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )


def _make_host_dir(root: Path, host_app: str) -> Path:
    """Create an isolated temp host dir recognized as `vless2socks` or `vless2socksLite`."""
    d = root / host_app
    (d / "mods").mkdir(parents=True, exist_ok=True)
    (d / "vless2socks").mkdir(parents=True, exist_ok=True)
    if host_app == "vless2socksLite":
        (d / "vless2socks" / "ipc_server.py").write_text(
            'IPC_PORT_VAR = "V2SLITE_IPC_PORT"\nDEFAULT_IPC_PORT = 10299\n',
            encoding="utf-8",
        )
    else:
        (d / "vless2socks" / "ipc_server.py").write_text(
            'IPC_PORT_VAR = "V2S_IPC_PORT"\nDEFAULT_IPC_PORT = 10199\n',
            encoding="utf-8",
        )
    return d


def _seed_rich_host_state(host_dir: Path, *, prefix: str = "src") -> None:
    """Populate `settings.json`, `system_profiles.json`, `logs/profile_tails.log`, and `instances.json`
    with realistic data PLUS deliberate secret traps to verify Zero-Export sanitization.
    """
    settings = {
        "lang": "ru",
        "chains": {
            "version": 1,
            "counter": 2,
            "chains": [
                {
                    "id": f"chain-1",
                    "name": f"{prefix}-Chain-Main",
                    "node": "Proxy-1",
                    "hops": [
                        {"kind": "proxy", "ref": "Proxy-1", "pool": ["Proxy-1", "Proxy-99"]},
                    ],
                    # Secret traps that MUST be stripped by Zero-Export:
                    "url": "vless://11111111-2222-3333-4444-555555555555@198.51.100.1:443?security=reality",
                    "pk": "PRIVATE_KEY_BASE64_DATA",
                    "token": "SUPER_SECRET_TOKEN_999",
                    "password": "TOP_SECRET_PASSWORD_777",
                },
                {
                    "id": f"chain-2",
                    "name": f"{prefix}-Chain-MissingProxy",
                    "node": "Proxy-99",
                    "hops": [{"kind": "proxy", "ref": "Proxy-99"}],
                    "peer_pk": "PEER_PK_SECRET_VALUE",
                    "vault": {"secret": "VAULT_SECRET_BLOB"},
                },
            ],
            "sets": [{"id": f"set-{prefix}", "name": f"Set {prefix}", "chains": ["chain-1"]}],
        },
        "split_probe_targets": [{"host": "example.com", "port": 443}],
        "system_tun": {"enabled": False, "mtu": 1500, "secret_key": "SUPER_SECRET_TOKEN_999"},
        "apps": {
            "version": 1,
            "watcher": True,
            "counters": {"i": 1},
            "instances": [
                {
                    "id": f"inst-{prefix}-1",
                    "name": f"{prefix}-Apps-Group",
                    "apps": [
                        {
                            "sys": "discord",
                            "name": "Discord",
                            "exe": "Discord.exe",
                            "subs": [
                                {
                                    "proto": "vless",
                                    "proxies": ["Proxy-1", "Proxy-99"],
                                    "auto": True,
                                    "url": "amneziawg://198.51.100.2:51820/?PrivateKey=PRIVATE_KEY_BASE64_DATA",
                                }
                            ],
                        }
                    ],
                    "api_token": "SUPER_SECRET_TOKEN_999",
                }
            ],
        },
    }
    (host_dir / "settings.json").write_text(
        json.dumps(settings, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    profiles_store = {
        "version": 1,
        "next_id": 10,
        "profiles": [
            {
                "id": 1,
                "logical": 1,
                "name": f"{prefix}-Profile-Bound",
                "pinned_sid": "Proxy-1",
                "pinned_port": 1081,
                "email": "user1@example.com",
                "url": "vless://aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee@198.51.100.3:443",
                "password": "TOP_SECRET_PASSWORD_777",
            },
            {
                "id": 2,
                "logical": 2,
                "name": f"{prefix}-Profile-Unbound",
                "pinned_sid": "Proxy-99",
                "pinned_port": 1099,
                "token": "SUPER_SECRET_TOKEN_999",
            },
        ],
        "retired": [
            {"id": 5, "state": "stuck", "tails": [{"kind": "dir", "path": "Profile-5"}]},
        ],
    }
    (host_dir / "system_profiles.json").write_text(
        json.dumps(profiles_store, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    (host_dir / "logs").mkdir(parents=True, exist_ok=True)
    (host_dir / "logs" / "profile_tails.log").write_text(
        "2026-12-08 08:00:00 [OK] Profile-5 clean check\n"
        "2026-12-08 08:01:00 [LEAK] vless://deadbeef-0000-0000-0000-000000000000@1.2.3.4:443\n"
        f"2026-12-08 08:02:00 [LEAK] {MOCK_GH_TOKEN}\n"
        "2026-12-08 08:03:00 [OK] Profile-5 tail kept\n",
        encoding="utf-8",
    )

    instances = [
        {"sid": "Proxy-1", "port": 1081, "url": "vless://secret-instance@198.51.100.1:443"},
    ]
    (host_dir / "instances.json").write_text(
        json.dumps(instances, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


class TestModPackagePackAndVerify(unittest.TestCase):
    """1. Packing all 3 mods (.v2smod), SHA-256 verification, tamper, path-traversal, and Zero-Secret checks."""

    def test_pack_all_three_mods_and_verify_checksums(self):
        with tempfile.TemporaryDirectory(prefix="v2s_mod_pack_") as td:
            out_dir = Path(td) / "dist"
            res = mp.pack_mod("all", REPO_ROOT, out_dir)
            self.assertTrue(res["ok"])
            self.assertEqual(set(res["packages"].keys()), {"chains", "apps", "profiles"})

            for mod_id in mp.SUPPORTED_MODS:
                pkg_path = Path(res["packages"][mod_id]["output"])
                self.assertTrue(pkg_path.is_file(), f"Missing packed archive for {mod_id}")
                v = mp.verify_mod_package(pkg_path)
                self.assertTrue(v["ok"])
                self.assertEqual(v["id"], mod_id)
                self.assertGreater(v["files_verified"], 0)
                self.assertIn("vless2socks", v["compatible_hosts"])
                self.assertIn("vless2socksLite", v["compatible_hosts"])

                # Check archive contents: mod_manifest.json, checksums.json, <mod_id>/manifest.json, no __pycache__/*.pyc
                with zipfile.ZipFile(pkg_path, "r") as zf:
                    names = zf.namelist()
                    self.assertIn("mod_manifest.json", names)
                    self.assertIn("checksums.json", names)
                    self.assertIn(f"{mod_id}/manifest.json", names)
                    self.assertFalse(any("__pycache__" in n or n.endswith(".pyc") for n in names))
                    checksums = json.loads(zf.read("checksums.json").decode("utf-8"))
                    self.assertEqual(checksums.get("algorithm"), "sha256")
                    self.assertIn(f"{mod_id}/manifest.json", checksums["files"])

    def test_pack_excludes_user_state_and_cache_files(self):
        with tempfile.TemporaryDirectory(prefix="v2s_mod_excl_") as td:
            src_root = Path(td) / "src_host"
            shutil.copytree(REPO_ROOT / "mods" / "apps", src_root / "mods" / "apps")
            # Plant forbidden cache & user-state files inside the temp mod dir
            (src_root / "mods" / "apps" / "__pycache__").mkdir(exist_ok=True)
            (src_root / "mods" / "apps" / "__pycache__" / "junk.pyc").write_bytes(b"\x00\x01\x02")
            (src_root / "mods" / "apps" / "settings.json").write_text('{"secret": "x"}', encoding="utf-8")
            (src_root / "mods" / "apps" / "debug.log").write_text("log line", encoding="utf-8")

            pkg_out = Path(td) / "apps.v2smod"
            mp.pack_mod("apps", src_root, pkg_out)
            v = mp.verify_mod_package(pkg_out)
            self.assertTrue(v["ok"])
            with zipfile.ZipFile(pkg_out, "r") as zf:
                names = zf.namelist()
                self.assertFalse(any("junk.pyc" in n for n in names))
                self.assertFalse(any(n.endswith("settings.json") for n in names))
                self.assertFalse(any(n.endswith("debug.log") for n in names))

    def test_tamper_detection_checksum_mismatch(self):
        with tempfile.TemporaryDirectory(prefix="v2s_mod_tamper_") as td:
            pkg = Path(td) / "chains.v2smod"
            mp.pack_mod("chains", REPO_ROOT, pkg)
            tampered = Path(td) / "chains_tampered.v2smod"
            with zipfile.ZipFile(pkg, "r") as zin, zipfile.ZipFile(tampered, "w", zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    data = zin.read(info.filename)
                    if info.filename == "chains/manifest.json":
                        data = data + b"\n"
                    zout.writestr(info, data)
            with self.assertRaises(mp.ModPackageError) as ctx:
                mp.verify_mod_package(tampered)
            self.assertEqual(ctx.exception.code, "checksum_mismatch")

    def test_path_traversal_and_abs_path_rejected(self):
        with tempfile.TemporaryDirectory(prefix="v2s_mod_trav_") as td:
            pkg = Path(td) / "apps.v2smod"
            mp.pack_mod("apps", REPO_ROOT, pkg)

            for bad_name in ("../evil.py", "apps/../../outside.txt", "/etc/passwd"):
                bad_pkg = Path(td) / f"bad_{abs(hash(bad_name))}.v2smod"
                with zipfile.ZipFile(pkg, "r") as zin, zipfile.ZipFile(bad_pkg, "w", zipfile.ZIP_DEFLATED) as zout:
                    for info in zin.infolist():
                        zout.writestr(info, zin.read(info.filename))
                    zout.writestr(bad_name, b"pwned")
                with self.assertRaises(mp.ModPackageError) as ctx:
                    mp.verify_mod_package(bad_pkg)
                self.assertEqual(ctx.exception.code, "path_traversal")

    def test_secret_and_user_state_rejected_in_verify(self):
        with tempfile.TemporaryDirectory(prefix="v2s_mod_sec_") as td:
            # 1) Secret inside a packaged .py file
            src_root = Path(td) / "host_sec"
            shutil.copytree(REPO_ROOT / "mods" / "apps", src_root / "mods" / "apps")
            (src_root / "mods" / "apps" / "leaked_secret.py").write_text(
                'LEAK = "vless://11111111-2222-3333-4444-555555555555@198.51.100.1:443"\n',
                encoding="utf-8",
            )
            with self.assertRaises(mp.ModPackageError) as ctx:
                mp.pack_mod("apps", src_root, Path(td) / "bad_sec.v2smod")
            self.assertEqual(ctx.exception.code, "secret_detected")

            # 2) Manually crafted archive with embedded secret + matching checksum -> verify must reject
            pkg = Path(td) / "clean.v2smod"
            mp.pack_mod("apps", REPO_ROOT, pkg)
            bad_sec_pkg = Path(td) / "crafted_secret.v2smod"
            payload = f'TOKEN = "{MOCK_GH_TOKEN}"\n'.encode("utf-8")
            with zipfile.ZipFile(pkg, "r") as zin, zipfile.ZipFile(bad_sec_pkg, "w", zipfile.ZIP_DEFLATED) as zout:
                checksums = json.loads(zin.read("checksums.json").decode("utf-8"))
                import hashlib

                checksums["files"]["apps/leak.py"] = hashlib.sha256(payload).hexdigest()
                for info in zin.infolist():
                    if info.filename == "checksums.json":
                        zout.writestr("checksums.json", json.dumps(checksums).encode("utf-8"))
                    else:
                        zout.writestr(info, zin.read(info.filename))
                zout.writestr("apps/leak.py", payload)
            with self.assertRaises(mp.ModPackageError) as ctx2:
                mp.verify_mod_package(bad_sec_pkg)
            self.assertEqual(ctx2.exception.code, "secret_detected")

    def test_cli_pack_and_verify_json(self):
        with tempfile.TemporaryDirectory(prefix="v2s_cli_pack_") as td:
            out_dir = Path(td) / "out"
            r = _run_cli(["pack", "all", "--app-dir", str(REPO_ROOT), "--out", str(out_dir), "--verify", "--json"])
            self.assertEqual(r.returncode, 0, f"stderr={r.stderr}\nstdout={r.stdout}")
            data = json.loads(r.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(set(data["verified"].keys()), {"chains", "apps", "profiles"})

            # Verify single package via CLI
            r2 = _run_cli(["verify", data["packages"]["profiles"]["output"], "--json"])
            self.assertEqual(r2.returncode, 0, r2.stderr)
            vdata = json.loads(r2.stdout)
            self.assertTrue(vdata["ok"])
            self.assertEqual(vdata["id"], "profiles")


class TestModInstallUninstallAndDiscover(unittest.TestCase):
    """2 & 3. Delete all mods from isolated temp Full & Lite dirs, independently install via
    `tools/mod_cli.py` AND `main.py --mod-cli`, verify `mod_host.discover()`, and uninstall
    with `--keep-data` vs `--purge-data`.
    """

    def test_install_each_mod_into_empty_full_and_lite_via_mod_cli_and_main_cli(self):
        with tempfile.TemporaryDirectory(prefix="v2s_mod_inst_") as td:
            root = Path(td)
            pkg_dir = root / "pkgs"
            mp.pack_mod("all", REPO_ROOT, pkg_dir)

            for via_main in (False, True):
                for host_app in ("vless2socks", "vless2socksLite"):
                    host_dir = _make_host_dir(root / f"run_{int(via_main)}", host_app)
                    # Ensure mods dir starts completely empty
                    shutil.rmtree(host_dir / "mods")
                    (host_dir / "mods").mkdir()
                    self.assertEqual(mod_host.discover(host_dir / "mods"), [])

                    installed_so_far: set[str] = set()
                    for mod_id in mp.SUPPORTED_MODS:
                        r = _run_cli(
                            [
                                "install",
                                mod_id,
                                "--app-dir",
                                str(host_dir),
                                "--pkg-dir",
                                str(pkg_dir),
                                "--json",
                            ],
                            via_main=via_main,
                        )
                        self.assertEqual(
                            r.returncode,
                            0,
                            f"install {mod_id} failed (via_main={via_main}, host={host_app}): {r.stderr}\n{r.stdout}",
                        )
                        payload = json.loads(r.stdout)
                        self.assertTrue(payload["ok"])
                        self.assertEqual(payload["id"], mod_id)
                        self.assertEqual(payload["host_app"], host_app)
                        self.assertTrue(payload["installed"])

                        installed_so_far.add(mod_id)
                        found = mod_host.discover(host_dir / "mods")
                        found_ids = {m.id for m in found}
                        self.assertEqual(found_ids, installed_so_far)
                        for m in found:
                            self.assertTrue(m.entry_path().is_file(), f"Missing entry for {m.id}")

                    # Verify `list --no-ping --json` sees all 3 installed and compatible
                    rl = _run_cli(
                        ["list", "--app-dir", str(host_dir), "--no-ping", "--json"],
                        via_main=via_main,
                    )
                    self.assertEqual(rl.returncode, 0, rl.stderr)
                    ldata = json.loads(rl.stdout)
                    self.assertEqual(ldata["host_app"], host_app)
                    by_id = {m["id"]: m for m in ldata["mods"]}
                    for mod_id in mp.SUPPORTED_MODS:
                        self.assertTrue(by_id[mod_id]["installed"])
                        self.assertTrue(by_id[mod_id]["compatible"])

    def test_uninstall_each_mod_keep_data_vs_purge_data(self):
        with tempfile.TemporaryDirectory(prefix="v2s_mod_uninst_") as td:
            root = Path(td)
            pkg_dir = root / "pkgs"
            mp.pack_mod("all", REPO_ROOT, pkg_dir)

            # A) --keep-data preserves user settings AND writes backup into runtime/mod_backups/
            host_keep = _make_host_dir(root / "keep_case", "vless2socks")
            _seed_rich_host_state(host_keep, prefix="keep")
            r_all = _run_cli(["install", "all", "--app-dir", str(host_keep), "--pkg-dir", str(pkg_dir), "--json"])
            self.assertEqual(r_all.returncode, 0, r_all.stderr)
            self.assertEqual({m.id for m in mod_host.discover(host_keep / "mods")}, set(mp.SUPPORTED_MODS))

            for mod_id in mp.SUPPORTED_MODS:
                ru = _run_cli(
                    ["uninstall", mod_id, "--app-dir", str(host_keep), "--keep-data", "--json"],
                    via_main=(mod_id == "profiles"),
                )
                self.assertEqual(ru.returncode, 0, f"uninstall --keep-data {mod_id}: {ru.stderr}")
                udata = json.loads(ru.stdout)
                self.assertTrue(udata["ok"])
                self.assertTrue(udata["removed"])
                self.assertTrue(udata["keep_data"])
                self.assertFalse((host_keep / "mods" / mod_id).exists())
                # Backup copy must exist in runtime/mod_backups/
                bkp_path = Path(udata["backup_path"])
                self.assertTrue(bkp_path.is_file())
                self.assertEqual(bkp_path.parent, host_keep / "runtime" / "mod_backups")

            self.assertEqual(mod_host.discover(host_keep / "mods"), [])
            # User settings files must remain intact on --keep-data
            s_after = json.loads((host_keep / "settings.json").read_text(encoding="utf-8"))
            self.assertIn("chains", s_after)
            self.assertIn("apps", s_after)
            self.assertTrue((host_keep / "system_profiles.json").is_file())

            # B) --purge-data removes mod directory AND purges mod-specific user data
            host_purge = _make_host_dir(root / "purge_case", "vless2socksLite")
            _seed_rich_host_state(host_purge, prefix="purge")
            r_all2 = _run_cli(["install", "all", "--app-dir", str(host_purge), "--pkg-dir", str(pkg_dir), "--json"])
            self.assertEqual(r_all2.returncode, 0, r_all2.stderr)

            for mod_id in mp.SUPPORTED_MODS:
                ru2 = _run_cli(["uninstall", mod_id, "--app-dir", str(host_purge), "--purge-data", "--json"])
                self.assertEqual(ru2.returncode, 0, f"uninstall --purge-data {mod_id}: {ru2.stderr}")
                udata2 = json.loads(ru2.stdout)
                self.assertTrue(udata2["ok"])
                self.assertTrue(udata2["removed"])
                self.assertFalse(udata2["keep_data"])
                self.assertFalse((host_purge / "mods" / mod_id).exists())

            self.assertEqual(mod_host.discover(host_purge / "mods"), [])
            s_purged = json.loads((host_purge / "settings.json").read_text(encoding="utf-8"))
            self.assertNotIn("chains", s_purged)
            self.assertNotIn("apps", s_purged)
            self.assertEqual(s_purged.get("lang"), "ru")  # unrelated host setting preserved
            self.assertFalse((host_purge / "system_profiles.json").exists())


class TestBidirectionalBackupAndImport(unittest.TestCase):
    """4. Bidirectional portable settings backup & import (`vless2socks <-> vless2socksLite`)
    for `chains`, `apps`, `profiles`, `all`; plain JSON & V2SBAK1; merge & replace;
    pre_import safety copy; Zero-Export; unbound_proxies reconciliation; `.v2sprof` auto-detect.
    """

    def _assert_zero_export_text(self, text: str) -> None:
        for marker in FORBIDDEN_SECRET_MARKERS:
            self.assertNotIn(marker, text, f"Zero-Export violation: found {marker!r} in backup!")

    def test_bidirectional_plain_and_encrypted_all_mods(self):
        directions = [
            ("vless2socks", "vless2socksLite"),
            ("vless2socksLite", "vless2socks"),
        ]
        with tempfile.TemporaryDirectory(prefix="v2s_mod_bidir_") as td:
            root = Path(td)
            for idx, (src_app, dst_app) in enumerate(directions):
                case_root = root / f"dir_{idx}"
                src_dir = _make_host_dir(case_root / "src", src_app)
                _seed_rich_host_state(src_dir, prefix=src_app)

                for mod_id in ("chains", "apps", "profiles", "all"):
                    # 1) Plain JSON backup -> import
                    plain_bak = case_root / f"{src_app}_to_{dst_app}_{mod_id}.plain.v2smodbak"
                    rb = _run_cli(
                        ["backup", mod_id, "--app-dir", str(src_dir), "--out", str(plain_bak), "--json"]
                    )
                    self.assertEqual(rb.returncode, 0, f"backup plain {mod_id}: {rb.stderr}")
                    b_res = json.loads(rb.stdout)
                    self.assertTrue(b_res["ok"])
                    self.assertFalse(b_res["encrypted"])
                    self.assertEqual(b_res["source_app"], src_app)

                    raw_text = plain_bak.read_text(encoding="utf-8")
                    self._assert_zero_export_text(raw_text)

                    dst_plain = _make_host_dir(case_root / f"dst_plain_{mod_id}", dst_app)
                    # Target only knows Proxy-1 (port 1081); Proxy-99 (port 1099) is missing!
                    (dst_plain / "instances.json").write_text(
                        json.dumps([{"sid": "Proxy-1", "port": 1081}]), encoding="utf-8"
                    )
                    ri = _run_cli(
                        ["import", str(plain_bak), "--mod", mod_id, "--app-dir", str(dst_plain), "--mode", "merge", "--json"]
                    )
                    self.assertEqual(ri.returncode, 0, f"import plain {mod_id}: {ri.stderr}")
                    i_res = json.loads(ri.stdout)
                    self.assertTrue(i_res["ok"])
                    self.assertEqual(i_res["source_app"], src_app)
                    self.assertEqual(i_res["target_app"], dst_app)
                    self.assertFalse(i_res["encrypted"])
                    self.assertGreater(i_res["imported"], 0)
                    # Unbound Proxy-99 must be reported cleanly without crashing
                    self.assertTrue(i_res["unbound_proxies"], f"Expected unbound_proxies for {mod_id}")
                    self.assertTrue(i_res["warnings"], f"Expected Russian warnings for {mod_id}")

                    # 2) Encrypted V2SBAK1 backup (via --password-env) -> wrong password fails -> right password succeeds
                    enc_bak = case_root / f"{src_app}_to_{dst_app}_{mod_id}.enc.v2smodbak"
                    secret_pwd = "My-Strong-Test-Pass-2026!"
                    rb_enc = _run_cli(
                        [
                            "backup",
                            mod_id,
                            "--app-dir",
                            str(src_dir),
                            "--out",
                            str(enc_bak),
                            "--password-env",
                            "V2S_TEST_BAK_PWD",
                            "--json",
                        ],
                        env_extra={"V2S_TEST_BAK_PWD": secret_pwd},
                    )
                    self.assertEqual(rb_enc.returncode, 0, f"backup enc {mod_id}: {rb_enc.stderr}")
                    b_enc = json.loads(rb_enc.stdout)
                    self.assertTrue(b_enc["encrypted"])
                    enc_bytes = enc_bak.read_bytes()
                    self.assertTrue(enc_bytes.startswith(mp.MAGIC))

                    # Verify decrypted payload also obeys Zero-Export
                    decrypted_json = mp.maybe_gunzip(mp.decrypt_v2sbak1(secret_pwd, enc_bytes)).decode("utf-8")
                    self._assert_zero_export_text(decrypted_json)

                    dst_enc = _make_host_dir(case_root / f"dst_enc_{mod_id}", dst_app)
                    (dst_enc / "instances.json").write_text(
                        json.dumps([{"sid": "Proxy-1", "port": 1081}]), encoding="utf-8"
                    )

                    # Missing password rejected
                    r_nopwd = _run_cli(["import", str(enc_bak), "--app-dir", str(dst_enc), "--json"])
                    self.assertEqual(r_nopwd.returncode, 1)
                    self.assertEqual(json.loads(r_nopwd.stderr)["code"], "password_required")

                    # Wrong password rejected
                    r_badpwd = _run_cli(
                        ["import", str(enc_bak), "--app-dir", str(dst_enc), "--password", "WRONG_PWD", "--json"]
                    )
                    self.assertEqual(r_badpwd.returncode, 1)
                    self.assertEqual(json.loads(r_badpwd.stderr)["code"], "decrypt_failed")

                    # Correct password succeeds (also test via main.py --mod-cli for `all`)
                    r_ok = _run_cli(
                        [
                            "import",
                            str(enc_bak),
                            "--mod",
                            mod_id,
                            "--app-dir",
                            str(dst_enc),
                            "--password-env",
                            "V2S_TEST_BAK_PWD",
                            "--json",
                        ],
                        via_main=(mod_id == "all"),
                        env_extra={"V2S_TEST_BAK_PWD": secret_pwd},
                    )
                    self.assertEqual(r_ok.returncode, 0, f"import enc {mod_id}: {r_ok.stderr}")
                    ok_res = json.loads(r_ok.stdout)
                    self.assertTrue(ok_res["ok"])
                    self.assertTrue(ok_res["encrypted"])
                    self.assertGreater(ok_res["imported"], 0)

    def test_merge_vs_replace_and_pre_import_safety_copies(self):
        with tempfile.TemporaryDirectory(prefix="v2s_mod_modes_") as td:
            root = Path(td)
            src = _make_host_dir(root / "src", "vless2socks")
            _seed_rich_host_state(src, prefix="src")

            bak = root / "all.v2smodbak"
            mp.backup_mod_settings("all", src, out_path=bak)

            # Seed target with existing local chain-1 (collision!), chain-local, app inst-local, Profile-1 (collision!), Profile-7
            dst = _make_host_dir(root / "dst", "vless2socksLite")
            orig_settings = {
                "lang": "en",
                "chains": {
                    "version": 1,
                    "counter": 10,
                    "chains": [
                        {"id": "chain-1", "name": "LOCAL-Chain-1", "node": "Proxy-1", "hops": []},
                        {"id": "chain-local", "name": "LOCAL-Only", "node": "Proxy-1", "hops": []},
                    ],
                    "sets": [],
                },
                "apps": {
                    "version": 1,
                    "watcher": False,
                    "counters": {},
                    "instances": [{"id": "inst-local", "name": "LocalGroup", "apps": []}],
                },
            }
            orig_profiles = {
                "version": 1,
                "next_id": 8,
                "profiles": [
                    {"id": 1, "logical": 1, "name": "LOCAL-Profile-1", "pinned_sid": "Proxy-1", "pinned_port": 1081},
                    {"id": 7, "logical": 2, "name": "LOCAL-Profile-7", "pinned_sid": "Proxy-1", "pinned_port": 1081},
                ],
                "retired": [],
            }
            (dst / "settings.json").write_text(json.dumps(orig_settings, indent=2), encoding="utf-8")
            (dst / "system_profiles.json").write_text(json.dumps(orig_profiles, indent=2), encoding="utf-8")
            (dst / "instances.json").write_text(json.dumps([{"sid": "Proxy-1", "port": 1081}]), encoding="utf-8")

            # 1) MERGE mode: keeps local items, skips colliding chain-1 & Profile-1, imports chain-2 & Profile-2
            m_res = mp.import_mod_settings(bak, dst, mod_id="all", mode="merge")
            self.assertTrue(m_res["ok"])
            self.assertEqual(m_res["mode"], "merge")
            self.assertGreater(m_res["skipped"], 0)
            self.assertEqual(m_res["replaced"], 0)

            # Verify automatic *.pre_import.json safety copies exist and match original files!
            pre_settings = dst / "settings.pre_import.json"
            pre_profiles = dst / "system_profiles.pre_import.json"
            self.assertTrue(pre_settings.is_file())
            self.assertTrue(pre_profiles.is_file())
            self.assertIn(str(pre_settings), m_res["pre_import_backups"])
            self.assertIn(str(pre_profiles), m_res["pre_import_backups"])
            self.assertEqual(json.loads(pre_settings.read_text(encoding="utf-8")), orig_settings)
            self.assertEqual(json.loads(pre_profiles.read_text(encoding="utf-8")), orig_profiles)

            merged_s = json.loads((dst / "settings.json").read_text(encoding="utf-8"))
            chain_ids = {c["id"] for c in merged_s["chains"]["chains"]}
            self.assertEqual(chain_ids, {"chain-1", "chain-local", "chain-2"})
            # Colliding chain-1 kept local version
            c1 = next(c for c in merged_s["chains"]["chains"] if c["id"] == "chain-1")
            self.assertEqual(c1["name"], "LOCAL-Chain-1")

            merged_p = json.loads((dst / "system_profiles.json").read_text(encoding="utf-8"))
            prof_ids = {p["id"] for p in merged_p["profiles"]}
            self.assertEqual(prof_ids, {1, 7, 2})
            # Profile-2 had logical=2 which collided with Profile-7's logical=2 -> reassigned to 3
            p2 = next(p for p in merged_p["profiles"] if p["id"] == 2)
            self.assertEqual(p2["logical"], 3)

            # 2) REPLACE mode: replaces local items with backup items
            r_res = mp.import_mod_settings(bak, dst, mod_id="all", mode="replace")
            self.assertTrue(r_res["ok"])
            self.assertEqual(r_res["mode"], "replace")
            self.assertGreater(r_res["replaced"], 0)

            rep_s = json.loads((dst / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual({c["id"] for c in rep_s["chains"]["chains"]}, {"chain-1", "chain-2"})
            c1_rep = next(c for c in rep_s["chains"]["chains"] if c["id"] == "chain-1")
            self.assertEqual(c1_rep["name"], "src-Chain-Main")

            rep_p = json.loads((dst / "system_profiles.json").read_text(encoding="utf-8"))
            self.assertEqual({p["id"] for p in rep_p["profiles"]}, {1, 2})

    def test_import_legacy_v2sprof_auto_detect(self):
        with tempfile.TemporaryDirectory(prefix="v2s_mod_v2sprof_") as td:
            root = Path(td)
            v2sprof = root / "legacy.v2sprof"
            doc = {
                "format": mp.PROFILES_BACKUP_FORMAT,
                "createdAtMs": 1700000000000,
                "sourceApp": "vless2socks",
                "profiles": [
                    {"id": 3, "logical": 1, "name": "Legacy-Prof", "pinned_sid": "Proxy-42", "pinned_port": 1042}
                ],
                "tails": [],
                "tails_log": ["2026-12-08 [OK] legacy line"],
            }
            v2sprof.write_text(json.dumps(doc), encoding="utf-8")

            dst = _make_host_dir(root / "dst", "vless2socksLite")
            (dst / "instances.json").write_text(json.dumps([{"sid": "Proxy-1", "port": 1081}]), encoding="utf-8")
            res = mp.import_mod_settings(v2sprof, dst, mod_id="all", mode="merge")
            self.assertTrue(res["ok"])
            self.assertEqual(res["format"], mp.PROFILES_BACKUP_FORMAT)
            self.assertEqual(res["applied_mods"], ["profiles"])
            self.assertEqual(res["imported"], 1)
            self.assertEqual(res["unbound_proxies"], [3])


class TestRealDistPackages(unittest.TestCase):
    """5. Verify the 3 real built packages in `C:\\proj\\vless2socks_mods_pkg\\dist\\`
    install cleanly into BOTH isolated temp `vless2socks` and temp `vless2socksLite` dirs.
    """

    def test_real_dist_packages_verify_and_install_into_both_hosts(self):
        self.assertTrue(DIST_PKG_DIR.is_dir(), f"Missing dist package directory: {DIST_PKG_DIR}")
        for mod_id in mp.SUPPORTED_MODS:
            pkg = DIST_PKG_DIR / f"vless2socks-{mod_id}-mod.v2smod"
            self.assertTrue(pkg.is_file(), f"Missing real built package: {pkg}")
            v = mp.verify_mod_package(pkg)
            self.assertTrue(v["ok"])
            self.assertEqual(v["id"], mod_id)

        with tempfile.TemporaryDirectory(prefix="v2s_real_dist_") as td:
            root = Path(td)
            for host_app in ("vless2socks", "vless2socksLite"):
                host_dir = _make_host_dir(root, host_app)
                # Start with empty mods/
                self.assertEqual(mod_host.discover(host_dir / "mods"), [])

                r = _run_cli(
                    [
                        "install",
                        "all",
                        "--app-dir",
                        str(host_dir),
                        "--pkg-dir",
                        str(DIST_PKG_DIR),
                        "--json",
                    ]
                )
                self.assertEqual(r.returncode, 0, f"install real dist into {host_app}: {r.stderr}\n{r.stdout}")
                res = json.loads(r.stdout)
                self.assertTrue(res["ok"])
                self.assertEqual(set(res["results"].keys()), set(mp.SUPPORTED_MODS))

                discovered = mod_host.discover(host_dir / "mods")
                self.assertEqual([m.id for m in discovered], ["apps", "chains", "profiles"])
                for m in discovered:
                    self.assertTrue(m.entry_path().is_file())
                    for py_file in m.dir.rglob("*.py"):
                        py_compile.compile(str(py_file), doraise=True)


if __name__ == "__main__":
    unittest.main()
