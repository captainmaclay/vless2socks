#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Repairs a missing, stub, or corrupted npm Claude Code native binary (bin/claude.exe).

Called by ensure_claude_cli.bat when bin/claude.exe fails the fast health check
(size < 1 MB stub, or crashes / exits non-zero on `claude.exe --version`, e.g.
Bun segfault after an interrupted npm auto-update while another profile holds
the binary open on Windows).

Repair order (all steps work even while other Claude Code profiles are running):
  1. Copy a healthy on-disk native binary matching package.json's version
     (node_modules/@anthropic-ai/claude-code-win32-x64, hoisted sibling, or
     retired npm temp dirs @anthropic-ai/.claude-code-*).
  2. Extract package/claude.exe from the local npm _cacache tarball matching
     package.json's version (SHA-verified, offline, no npm locks).
  3. Fall back to any healthy on-disk native binary (even an older version) or
     any healthy cached tarball from _cacache.

Replacements are staged to bin/claude.exe.repair.tmp, verified with `--version`,
and swapped atomically (renaming a locked broken exe aside to *.broken.* if needed).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Callable, Optional

MIN_NATIVE_BYTES = 1_000_000
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_TGZ_RE = re.compile(r"claude-code-win32-x64-([0-9]+\.[0-9]+\.[0-9]+(?:[-+][^/]+)?)\.tgz$", re.I)
_VER_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)\b")


def is_pe_executable(path: Path) -> bool:
    """Quick PE header check (MZ + PE\\0\\0) so we never spawn a text stub or garbage file."""
    try:
        with path.open("rb") as f:
            dos = f.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return False
            e_lfanew = struct.unpack_from("<I", dos, 60)[0]
            if e_lfanew < 64 or e_lfanew > 16 * 1024 * 1024:
                return False
            f.seek(e_lfanew)
            return f.read(4) == b"PE\x00\x00"
    except OSError:
        return False


def parse_version(text: str) -> Optional[str]:
    m = _VER_RE.search(text or "")
    return m.group(1) if m else None


def _ver_key(ver: str) -> tuple:
    parts = re.split(r"[.-]", ver)
    out = []
    for p in parts:
        out.append((0, int(p)) if p.isdigit() else (1, p))
    return tuple(out)


def is_healthy(
    exe: Path,
    *,
    min_size: int = MIN_NATIVE_BYTES,
    timeout: float = 15.0,
    check_pe: bool = True,
) -> Optional[str]:
    """Returns version string (e.g. '2.1.332') if exe is a working native binary, else None."""
    try:
        st = exe.stat()
    except OSError:
        return None
    if not exe.is_file() or st.st_size < min_size:
        return None
    if check_pe and not is_pe_executable(exe):
        return None
    try:
        r = subprocess.run(
            [str(exe), "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out = (r.stdout or "").strip()
    if not out:
        return None
    return parse_version(out) or out


def package_version(pkg_dir: Path) -> Optional[str]:
    try:
        data = json.loads((pkg_dir / "package.json").read_text(encoding="utf-8"))
        ver = data.get("version")
        return str(ver).strip() if ver else None
    except (OSError, ValueError, TypeError):
        return None


def cleanup_broken(bin_dir: Path, exe_name: str = "claude.exe") -> None:
    """Best-effort cleanup of stale *.broken.* and *.repair.tmp files left by earlier repairs."""
    if not bin_dir.is_dir():
        return
    for pattern in (f"{exe_name}.broken.*", f"{exe_name}.repair.tmp"):
        for p in bin_dir.glob(pattern):
            try:
                p.unlink()
            except OSError:
                pass


def _swap_staged(tmp: Path, dest: Path, health_fn: Callable[[Path], Optional[str]]) -> Optional[str]:
    """Verifies tmp with health_fn, moves broken dest aside if locked, and atomically replaces dest."""
    ver = health_fn(tmp)
    if not ver:
        try:
            tmp.unlink()
        except OSError:
            pass
        return None
    try:
        if dest.exists():
            try:
                dest.unlink()
            except OSError:
                aside = dest.parent / f"{dest.name}.broken.{os.getpid()}.{int(time.time())}"
                os.replace(dest, aside)
        os.replace(tmp, dest)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return None
    cleanup_broken(dest.parent, dest.name)
    return health_fn(dest)


def install_from_file(
    src: Path,
    dest: Path,
    *,
    health_fn: Callable[[Path], Optional[str]] = is_healthy,
) -> Optional[str]:
    """Copies src into dest via a verified temp file and atomic replace."""
    try:
        if dest.exists() and os.path.samefile(src, dest):
            return health_fn(dest)
    except OSError:
        pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f"{dest.name}.repair.tmp"
    try:
        shutil.copyfile(src, tmp)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return None
    return _swap_staged(tmp, dest, health_fn)


def disk_candidates(pkg_dir: Path) -> list[Path]:
    """On-disk places where a healthy win32-x64 claude.exe may already sit."""
    scope = pkg_dir.parent
    cands: list[Path] = [
        pkg_dir / "node_modules" / "@anthropic-ai" / "claude-code-win32-x64" / "claude.exe",
        scope / "claude-code-win32-x64" / "claude.exe",
    ]
    if scope.is_dir():
        retired = sorted(
            (p for p in scope.iterdir() if p.is_dir() and p.name.startswith(".claude-code-")),
            key=lambda p: p.stat().st_mtime if p.exists() else 0,
            reverse=True,
        )
        for d in retired:
            cands.append(d / "node_modules" / "@anthropic-ai" / "claude-code-win32-x64" / "claude.exe")
            cands.append(d / "bin" / "claude.exe")
    out: list[Path] = []
    seen: set[str] = set()
    for p in cands:
        key = str(p).lower()
        if key not in seen and p.is_file():
            seen.add(key)
            out.append(p)
    return out


def default_cache_dirs() -> list[Path]:
    dirs: list[Path] = []
    for env_key, sub in (
        ("V2S_NPM_CACHE", ""),
        ("npm_config_cache", ""),
        ("LOCALAPPDATA", "npm-cache"),
        ("APPDATA", "npm-cache"),
    ):
        val = os.environ.get(env_key)
        if not val:
            continue
        p = Path(val) / sub if sub else Path(val)
        if p.is_dir() and p not in dirs:
            dirs.append(p)
    return dirs


def _integrity_to_blob(cacache: Path, integrity: str) -> Optional[Path]:
    if not integrity or "-" not in integrity:
        return None
    algo, b64 = integrity.split("-", 1)
    algo = algo.lower().strip()
    if algo not in ("sha512", "sha256", "sha384", "sha1"):
        return None
    try:
        digest_hex = base64.b64decode(b64).hex()
    except (ValueError, TypeError):
        return None
    if len(digest_hex) < 8:
        return None
    blob = cacache / "content-v2" / algo / digest_hex[:2] / digest_hex[2:4] / digest_hex[4:]
    return blob if blob.is_file() else None


def verify_integrity(path: Path, integrity: str) -> bool:
    if not integrity or "-" not in integrity:
        return True
    algo, b64 = integrity.split("-", 1)
    algo = algo.lower().strip()
    try:
        expected = base64.b64decode(b64).hex()
        h = hashlib.new(algo)
    except (ValueError, TypeError):
        return False
    try:
        with path.open("rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        return False
    return h.hexdigest().lower() == expected.lower()


def find_cached_tarballs(
    cache_dirs: list[Path],
    wanted_version: Optional[str] = None,
) -> list[tuple[str, Path, str]]:
    """Returns [(version, blob_path, integrity), ...] ordered: wanted_version first, then newest."""
    by_ver: dict[str, tuple[float, Path, str]] = {}
    for cache_dir in cache_dirs:
        cacache = cache_dir / "_cacache" if (cache_dir / "_cacache").is_dir() else cache_dir
        idx_dir = cacache / "index-v5"
        if not idx_dir.is_dir():
            continue
        for root, _, files in os.walk(idx_dir):
            for name in files:
                idx_file = Path(root) / name
                try:
                    text = idx_file.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if "claude-code-win32-x64-" not in text:
                    continue
                for line in text.splitlines():
                    if "claude-code-win32-x64-" not in line or "\t" not in line:
                        continue
                    try:
                        entry = json.loads(line.split("\t", 1)[1])
                    except ValueError:
                        continue
                    m = _TGZ_RE.search(str(entry.get("key") or ""))
                    if not m:
                        continue
                    ver = m.group(1)
                    integrity = str(entry.get("integrity") or "")
                    blob = _integrity_to_blob(cacache, integrity)
                    if not blob:
                        continue
                    ts = float(entry.get("time") or 0)
                    prev = by_ver.get(ver)
                    if prev is None or ts > prev[0]:
                        by_ver[ver] = (ts, blob, integrity)
    items = [(ver, blob, integrity) for ver, (_, blob, integrity) in by_ver.items()]
    items.sort(key=lambda x: _ver_key(x[0]), reverse=True)
    if wanted_version:
        items.sort(key=lambda x: 0 if x[0] == wanted_version else 1)
    return items


def install_from_tarball(
    tgz_path: Path,
    integrity: str,
    dest: Path,
    *,
    health_fn: Callable[[Path], Optional[str]] = is_healthy,
) -> Optional[str]:
    """Verifies tarball integrity, extracts package/claude.exe to a staged temp file, and swaps into dest."""
    if not verify_integrity(tgz_path, integrity):
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f"{dest.name}.repair.tmp"
    try:
        with tarfile.open(tgz_path, "r:gz") as tf:
            member = next(
                (m for m in tf.getmembers() if m.isfile() and m.name.replace("\\", "/").endswith("/claude.exe")),
                None,
            )
            if member is None:
                return None
            src_f = tf.extractfile(member)
            if src_f is None:
                return None
            with src_f, tmp.open("wb") as out_f:
                shutil.copyfileobj(src_f, out_f, length=1024 * 1024)
    except (OSError, tarfile.TarError):
        try:
            tmp.unlink()
        except OSError:
            pass
        return None
    return _swap_staged(tmp, dest, health_fn)


def repair(
    pkg_dir: Path,
    *,
    cache_dirs: Optional[list[Path]] = None,
    health_fn: Callable[[Path], Optional[str]] = is_healthy,
) -> tuple[bool, str]:
    """Ensures pkg_dir/bin/claude.exe is healthy; returns (ok, human_message)."""
    exe = pkg_dir / "bin" / "claude.exe"
    cur_ver = health_fn(exe)
    if cur_ver:
        return True, f"already healthy ({cur_ver})"

    wanted = package_version(pkg_dir)
    fallback_disk: Optional[tuple[Path, str]] = None

    # 1. On-disk native binaries (prefer exact match to package.json)
    for cand in disk_candidates(pkg_dir):
        ver = health_fn(cand)
        if not ver:
            continue
        if wanted is None or ver == wanted:
            installed = install_from_file(cand, exe, health_fn=health_fn)
            if installed:
                return True, f"{installed} from {cand.parent.name}"
        elif fallback_disk is None:
            fallback_disk = (cand, ver)

    # 2. Local npm _cacache tarball matching wanted version (or newest if no disk fallback)
    cdirs = default_cache_dirs() if cache_dirs is None else cache_dirs
    tarballs = find_cached_tarballs(cdirs, wanted_version=wanted)
    for ver, blob, integrity in tarballs:
        if fallback_disk is not None and wanted is not None and ver != wanted:
            break
        installed = install_from_tarball(blob, integrity, exe, health_fn=health_fn)
        if installed:
            return True, f"{installed} from npm cache"

    # 3. Fallback to any healthy on-disk binary (e.g. previous version still locked by another profile)
    if fallback_disk is not None:
        cand, _ = fallback_disk
        installed = install_from_file(cand, exe, health_fn=health_fn)
        if installed:
            return True, f"{installed} from {cand.parent.name} (fallback)"

    return False, "no healthy local binary or cached tarball found"


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Repair npm Claude Code native binary")
    ap.add_argument(
        "--pkg",
        default=os.environ.get("V2S_CLAUDE_PKG")
        or str(Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules" / "@anthropic-ai" / "claude-code"),
    )
    ap.add_argument("--cache", action="append", default=None, help="Optional npm cache dir override")
    args = ap.parse_args(argv)
    cache_dirs = [Path(c) for c in args.cache] if args.cache else None
    ok, msg = repair(Path(args.pkg), cache_dirs=cache_dirs)
    if ok:
        print(f"[+] Claude Code CLI repaired ({msg}).")
        return 0
    print(f"[!] Local Claude Code CLI repair could not restore binary: {msg}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
