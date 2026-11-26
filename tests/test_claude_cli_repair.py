"""Tests for new_claude/repair_claude_cli.py and new_claude/ensure_claude_cli.bat.

Covers the 26.11.2026 Bun segfault bug: a background npm auto-update while another
profile's claude.exe is running can leave bin/claude.exe full-sized (~405 MB) yet
corrupted (crashing with exit code 3 on `--version`). ensure_claude_cli.bat must
detect broken/corrupted binaries, not just <1 MB stubs, and repair them safely
without needing to close running profiles.
"""

import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "new_claude"))

import repair_claude_cli as rcc  # noqa: E402

ENSURE_BAT = ROOT / "new_claude" / "ensure_claude_cli.bat"


def _make_fake_tgz(cache_dir: Path, version: str, payload: bytes) -> Path:
    """Writes a valid npm _cacache index-v5 + content-v2 entry for claude-code-win32-x64."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name="package/claude.exe")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    tgz_bytes = buf.getvalue()
    digest = hashlib.sha512(tgz_bytes).digest()
    digest_hex = digest.hex()
    integrity = "sha512-" + base64.b64encode(digest).decode("ascii")

    cacache = cache_dir / "_cacache"
    blob = cacache / "content-v2" / "sha512" / digest_hex[:2] / digest_hex[2:4] / digest_hex[4:]
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(tgz_bytes)

    idx = cacache / "index-v5" / "aa" / "bb" / f"idx_{version}"
    idx.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "key": (
            f"make-fetch-happen:request-cache:https://registry.npmjs.org/"
            f"@anthropic-ai/claude-code-win32-x64/-/claude-code-win32-x64-{version}.tgz"
        ),
        "integrity": integrity,
        "time": 1795693453908,
        "size": len(tgz_bytes),
    }
    line = "deadbeef\t" + json.dumps(entry) + "\n"
    idx.write_text(line, encoding="utf-8")
    return blob


def _fake_health(path: Path):
    """Stub health check keyed by magic marker inside fake binary files."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if data.startswith(b"GOOD:"):
        return data.decode("ascii").split(":", 1)[1].strip()
    return None


class RepairClaudeCliTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="v2s_rcc_")
        self.tmp = Path(self._td.name)
        self.scope = self.tmp / "node_modules" / "@anthropic-ai"
        self.pkg = self.scope / "claude-code"
        (self.pkg / "bin").mkdir(parents=True)
        (self.pkg / "package.json").write_text(json.dumps({"version": "2.1.332"}), encoding="utf-8")
        self.exe = self.pkg / "bin" / "claude.exe"
        self.native = self.pkg / "node_modules" / "@anthropic-ai" / "claude-code-win32-x64" / "claude.exe"
        self.cache = self.tmp / "npm-cache"

    def tearDown(self):
        self._td.cleanup()

    def test_already_healthy_noop(self):
        self.exe.write_bytes(b"GOOD:2.1.332")
        ok, msg = rcc.repair(self.pkg, cache_dirs=[self.cache], health_fn=_fake_health)
        self.assertTrue(ok)
        self.assertIn("already healthy", msg)

    def test_repairs_corrupted_exe_from_matching_native(self):
        self.exe.write_bytes(b"CORRUPT_SEGFAULT")
        self.native.parent.mkdir(parents=True)
        self.native.write_bytes(b"GOOD:2.1.332")

        ok, msg = rcc.repair(self.pkg, cache_dirs=[self.cache], health_fn=_fake_health)
        self.assertTrue(ok, msg)
        self.assertEqual(self.exe.read_bytes(), b"GOOD:2.1.332")
        self.assertFalse((self.pkg / "bin" / "claude.exe.repair.tmp").exists())

    def test_prefers_matching_cache_version_over_older_native(self):
        """Matches the 26.11.2026 failure: package.json=2.1.332, bin=corrupted, native=rolled-back 2.1.331, cache=2.1.332."""
        self.exe.write_bytes(b"CORRUPT_CHIMERA_332_331")
        self.native.parent.mkdir(parents=True)
        self.native.write_bytes(b"GOOD:2.1.331")
        _make_fake_tgz(self.cache, "2.1.332", b"GOOD:2.1.332")

        ok, msg = rcc.repair(self.pkg, cache_dirs=[self.cache], health_fn=_fake_health)
        self.assertTrue(ok, msg)
        self.assertIn("2.1.332", msg)
        self.assertIn("npm cache", msg)
        self.assertEqual(self.exe.read_bytes(), b"GOOD:2.1.332")

    def test_falls_back_to_older_native_when_cache_missing_or_corrupt(self):
        self.exe.write_bytes(b"CORRUPT")
        self.native.parent.mkdir(parents=True)
        self.native.write_bytes(b"GOOD:2.1.331")
        blob = _make_fake_tgz(self.cache, "2.1.332", b"GOOD:2.1.332")
        blob.write_bytes(b"truncated_tarball")  # integrity check must reject this

        ok, msg = rcc.repair(self.pkg, cache_dirs=[self.cache], health_fn=_fake_health)
        self.assertTrue(ok, msg)
        self.assertIn("2.1.331", msg)
        self.assertEqual(self.exe.read_bytes(), b"GOOD:2.1.331")

    def test_recovers_from_retired_npm_dir_when_both_bin_and_native_corrupted(self):
        """Matches state at 14:48:14 before rollback: both bin & native corrupted, retired .claude-code-* holds healthy 2.1.331."""
        self.exe.write_bytes(b"CORRUPT")
        self.native.parent.mkdir(parents=True)
        self.native.write_bytes(b"CORRUPT")
        retired = (
            self.scope
            / ".claude-code-mEIP8Bfk"
            / "node_modules"
            / "@anthropic-ai"
            / "claude-code-win32-x64"
            / "claude.exe"
        )
        retired.parent.mkdir(parents=True)
        retired.write_bytes(b"GOOD:2.1.331")

        ok, msg = rcc.repair(self.pkg, cache_dirs=[self.cache], health_fn=_fake_health)
        self.assertTrue(ok, msg)
        self.assertEqual(self.exe.read_bytes(), b"GOOD:2.1.331")

    def test_is_pe_executable_rejects_stub_and_accepts_python_exe(self):
        stub = self.tmp / "stub.exe"
        stub.write_text("placeholder stub", encoding="utf-8")
        self.assertFalse(rcc.is_pe_executable(stub))
        self.assertTrue(rcc.is_pe_executable(Path(sys.executable)))

    def test_ensure_bat_crlf_and_health_check(self):
        raw = ENSURE_BAT.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "ensure_claude_cli.bat must not have UTF-8 BOM")
        self.assertIn(b"\r\n", raw, "cmd.exe needs CRLF line endings")
        text = raw.decode("utf-8")
        self.assertIn("--version", text)
        self.assertIn("repair_claude_cli.py", text)
        self.assertIn("$env:SCOPE", text)

    def test_ensure_bat_end_to_end_replaces_broken_exe_with_python_copy(self):
        """Real cmd.exe run of ensure_claude_cli.bat using a >1 MB valid PE (copied python or dummy)."""
        # Use a real >1 MB PE binary that exits 0 on `--version` (cmd.exe / python.exe / node.exe).
        candidates = [Path(p) for p in (sys.executable, r"C:\Program Files\nodejs\node.exe") if p]
        real_exe = next((p for p in candidates if p.is_file() and p.stat().st_size >= 1_000_000), None)
        if real_exe is None:
            self.skipTest("no >1 MB PE binary with --version available")
        # Broken >1 MB file: real PE prefix won't be needed because ensure_bat runs repair_claude_cli.py
        # when exe is missing; test stub (<1 MB) -> repaired from native by real ensure_claude_cli.bat!
        self.exe.write_bytes(b"stub placeholder")
        self.native.parent.mkdir(parents=True)
        self.native.write_bytes(real_exe.read_bytes())
        # Write package.json without version so native matches directly
        (self.pkg / "package.json").write_text("{}", encoding="utf-8")
        env = os.environ.copy()
        env["V2S_CLAUDE_PKG"] = str(self.pkg)
        env["V2S_CLAUDE_LOCK"] = str(self.tmp / "repair.lock")
        env["V2S_NPM_CACHE"] = str(self.cache)
        r = subprocess.run(
            ["cmd.exe", "/c", str(ENSURE_BAT)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
        self.assertEqual(self.exe.stat().st_size, real_exe.stat().st_size)


if __name__ == "__main__":
    unittest.main()
