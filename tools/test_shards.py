#!/usr/bin/env python3
"""Parallel test run of vless2socks: the modules split into shards, every shard run by its own subagent
(TESTING.md, decision of the user 08.11.2026).

    python tools/test_shards.py split 4 <dir>          # <dir>/shard1.txt .. shard4.txt (module names)
    python tools/test_shards.py run <shard.txt> <out>  # every module of the shard ALONE, timeout per module
    python tools/test_shards.py summary <dir>          # all <dir>/res*.txt: counts, failures, timeouts

Every module runs in its own process (`python -m unittest tests.<module>`): one module can never hang or break the
next one (a single-process `run_tests.py --all` hung on 08.11.2026 while every module passes alone).
"""

from __future__ import annotations

import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
TIMEOUT_S = 240


def python() -> str:
    venv = ROOT / ".venv" / "Scripts" / "python.exe"
    return str(venv) if venv.exists() else sys.executable


def modules() -> list[str]:
    return sorted(p.stem for p in (ROOT / "tests").glob("test_*.py"))


def split(n: int, out_dir: pathlib.Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    shards: list[list[str]] = [[] for _ in range(n)]
    for i, m in enumerate(modules()):
        shards[i % n].append(m)
    for i, items in enumerate(shards, 1):
        (out_dir / f"shard{i}.txt").write_text("\n".join(items) + "\n", encoding="utf-8")
        print(f"shard{i}.txt: {len(items)} modules")


def run(shard: pathlib.Path, out: pathlib.Path) -> int:
    mods = [m for m in shard.read_text(encoding="utf-8").split() if m]
    bad = 0
    with out.open("w", encoding="utf-8") as f:
        for m in mods:
            t0 = time.time()
            try:
                r = subprocess.run([python(), "-X", "utf8", "-m", "unittest", f"tests.{m}"], cwd=ROOT,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=TIMEOUT_S)
                tail = [ln for ln in r.stderr.splitlines() if ln.startswith(("Ran ", "OK", "FAILED"))]
                f.write(f"{m}: rc={r.returncode} {time.time() - t0:.0f}s {' '.join(tail)}\n")
                for ln in r.stderr.splitlines():
                    if ln.startswith(("FAIL:", "ERROR:")):
                        f.write(f"    {ln}\n")
                bad += r.returncode != 0
            except subprocess.TimeoutExpired:
                f.write(f"{m}: TIMEOUT {TIMEOUT_S}s\n")
                bad += 1
            f.flush()
        f.write("DONE\n")
    return 1 if bad else 0


def summary(out_dir: pathlib.Path) -> int:
    ok = bad = 0
    for res in sorted(out_dir.glob("res*.txt")):
        for ln in res.read_text(encoding="utf-8").splitlines():
            if ": rc=0 " in ln:
                ok += 1
            elif ln.startswith("test_"):
                bad += 1
                print(f"{res.name}: {ln}")
            elif ln.startswith("    "):
                print(ln)
    print(f"modules OK: {ok}, not OK: {bad}")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "split":
        split(int(argv[1]), pathlib.Path(argv[2]))
        return 0
    if len(argv) == 3 and argv[0] == "run":
        return run(pathlib.Path(argv[1]), pathlib.Path(argv[2]))
    if len(argv) == 2 and argv[0] == "summary":
        return summary(pathlib.Path(argv[1]))
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
