#!/usr/bin/env python3
"""Parallel test run of vless2socks: the modules split into shards, every shard run by its own subagent
(TESTING.md, decision of the user 08.11.2026).

    python tools/test_shards.py split 4 <dir>          # <dir>/shard1.txt .. shard4.txt (module names)
    python tools/test_shards.py run <shard.txt> <out>  # every module of the shard ALONE, timeout per module
    python tools/test_shards.py summary <dir>          # all <dir>/res*.txt: counts, failures, timeouts
    python tools/test_shards.py par [N] <dir>          # all in one: N workers (default: CPU threads) take modules
                                                       # from one queue (slowest known first), failed modules
                                                       # re-run ALONE, summary (skill vless2socks-tests)
    python tools/test_shards.py affected <dir> [file ...]
                                                       # only the test modules that import (directly or not) the
                                                       # changed files: the given ones, else every *.py changed
                                                       # since the last ALL OK run (tests/.last_green); same
                                                       # queue, as many workers as CPU threads (11.11.2026)
    python tools/test_shards.py which [file ...]       # print what `affected` would run, run nothing

Every module runs in its own process (`python -m unittest tests.<module>`): one module can never hang or break the
next one (a single-process `run_tests.py --all` hung on 08.11.2026 while every module passes alone).
Rule (decision of the user 11.11.2026, TESTING.md): after a change run `affected`; the full `par` only when shared
code changed (the graph then pulls most modules anyway), before a commit / release, or after a large change.
"""

from __future__ import annotations

import ast
import json
import os
import pathlib
import queue
import re
import subprocess
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
TIMEOUT_S = 240
GREEN = ROOT / "tests" / ".last_green"                # mtime = the last ALL OK run
TIMES = ROOT / "tests" / ".module_times.json"        # seconds per module of the last runs (slowest first)
SKIP_DIRS = {".venv", "build", "dist", "runtime", "instances", "__pycache__", ".git", "checkpoints", "logs"}


def workers() -> int:
    """Half the CPU threads: measured 11.11.2026 on 16 threads - 6 shards 396 s, 12 shards 726 s (GUI tests hit the
    240 s timeout and timing checks under load, then the re-run alone); the queue keeps every worker busy."""
    return max(2, (os.cpu_count() or 4) // 2)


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
    ok = bad = ran = 0
    for res in sorted(out_dir.glob("res*.txt")):
        for ln in res.read_text(encoding="utf-8").splitlines():
            m = re.search(r" Ran (\d+) tests?", ln)
            if m and ln.startswith("test_"):
                ran += int(m.group(1))
            if ": rc=0 " in ln:
                ok += 1
            elif ln.startswith("test_"):
                bad += 1
                print(f"{res.name}: {ln}")
            elif ln.startswith("    "):
                print(ln)
    print(f"modules OK: {ok}, not OK: {bad}, tests ran: {ran}")
    return 1 if bad else 0


def failed(res: pathlib.Path) -> list[str]:
    return [ln.split(":", 1)[0] for ln in res.read_text(encoding="utf-8").splitlines()
            if ln.startswith("test_") and ": rc=0 " not in ln]


# ── which tests a change touches: the import graph of the project ──
def _project_files() -> dict[str, pathlib.Path]:
    """Module name -> file for every *.py of the project (top-level, packages, mods/*, tests). A short name
    (chain_front for vless2socks/chain_front.py, chains_console for mods/chains/...) is what imports use too."""
    out: dict[str, pathlib.Path] = {}
    for p in ROOT.rglob("*.py"):
        rel = p.relative_to(ROOT)
        if SKIP_DIRS & set(rel.parts[:-1]):
            continue
        out.setdefault(p.stem, p)
        if len(rel.parts) > 1 and rel.parts[0] != "mods":
            out[".".join(rel.with_suffix("").parts)] = p     # vless2socks.chain_front, tests.test_x
    return out


def _imports(path: pathlib.Path, names: dict) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), str(path))
    except (SyntaxError, UnicodeDecodeError, OSError):
        return set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                found.add(a.name)
                found.add(a.name.rsplit(".", 1)[-1])
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            found.add(base)
            found.add(base.rsplit(".", 1)[-1])
            for a in node.names:                              # from vless2socks import chain_front
                found.add(f"{base}.{a.name}" if base else a.name)
                found.add(a.name)
    return {str(names[n].resolve()) for n in found if n in names}


def affected_modules(changed: list[pathlib.Path]) -> list[str]:
    """The test modules that import a changed file directly or through other project modules; a changed test
    module itself; everything when the test machinery (tests/__init__.py, this tool) changed."""
    names = _project_files()
    files = {str(p.resolve()) for p in names.values()}
    changed_set = {str(p.resolve()) for p in changed}
    machinery = {str((ROOT / "tests" / "__init__.py").resolve()), str(pathlib.Path(__file__).resolve())}
    if changed_set & machinery:
        return modules()
    users: dict[str, set[str]] = {}                           # file -> files importing it
    for f in files:
        for dep in _imports(pathlib.Path(f), names):
            users.setdefault(dep, set()).add(f)
    # hubs (gui.py imports nearly everything and nearly every test imports it): a change does not spread THROUGH
    # them - else one changed helper selects ~all modules; a test that reaches it only via a hub is taken when it
    # names the changed module in its source (patches, direct calls). A changed hub itself spreads as usual.
    hubs = {str(p.resolve()) for p in (ROOT / "gui.py",) if p.exists()} - changed_set
    hit, todo = set(changed_set), list(changed_set)
    while todo:
        for u in users.get(todo.pop(), ()):
            if u not in hit:
                hit.add(u)
                if u not in hubs:
                    todo.append(u)
    tests_dir = (ROOT / "tests").resolve()
    stems = {pathlib.Path(c).stem for c in changed_set}
    pattern = re.compile(r"\b(" + "|".join(map(re.escape, stems)) + r")\b") if stems else None
    out = set()
    for t in tests_dir.glob("test_*.py"):
        f = str(t.resolve())
        if f in hit:
            out.add(t.stem)
        elif pattern is not None:
            try:
                if pattern.search(t.read_text(encoding="utf-8-sig")):
                    out.add(t.stem)
            except OSError:
                pass
    return sorted(out)


def changed_since_green() -> list[pathlib.Path]:
    """Every project *.py newer than the last ALL OK run; None-like (all) when there was none."""
    if not GREEN.exists():
        return [pathlib.Path(p) for p in {str(v) for v in _project_files().values()}]
    since = GREEN.stat().st_mtime
    return [p for p in {pathlib.Path(str(v)) for v in _project_files().values()} if p.stat().st_mtime > since]


# ── the run: one queue, N workers, each module alone in its own process ──
def _load_times() -> dict:
    try:
        return json.loads(TIMES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _run_one(m: str, f, lock: threading.Lock, times: dict) -> bool:
    t0 = time.time()
    lines: list[str] = []
    # a heavy module (apps_mod ~110 s alone) needs more under the parallel load: 3x its known time, at least 240 s -
    # a timeout means a re-run alone, which costs more than waiting (11.11.2026: 196 of 446 s were re-runs)
    limit = max(TIMEOUT_S, 3 * float(times.get(m, 0) or 0))
    try:
        r = subprocess.run([python(), "-X", "utf8", "-m", "unittest", f"tests.{m}"], cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=limit)
        tail = [ln for ln in r.stderr.splitlines() if ln.startswith(("Ran ", "OK", "FAILED"))]
        lines.append(f"{m}: rc={r.returncode} {time.time() - t0:.0f}s {' '.join(tail)}")
        lines += [f"    {ln}" for ln in r.stderr.splitlines() if ln.startswith(("FAIL:", "ERROR:"))]
        ok = r.returncode == 0
    except subprocess.TimeoutExpired:
        lines.append(f"{m}: TIMEOUT {limit:.0f}s")
        ok = False
    with lock:
        if ok or m not in times:                  # a timeout is not the module's time
            times[m] = round(time.time() - t0, 1)
        f.write("\n".join(lines) + "\n")
        f.flush()
    return ok


def run_queue(mods: list[str], n: int, out: pathlib.Path) -> list[str]:
    """Slowest known first; n workers; one result file. Returns the failed modules."""
    times = _load_times()
    q: "queue.Queue[str]" = queue.Queue()
    for m in sorted(mods, key=lambda x: -float(times.get(x, 60))):
        q.put(m)
    lock = threading.Lock()
    bad: list[str] = []
    with out.open("w", encoding="utf-8") as f:
        def worker():
            while True:
                try:
                    m = q.get_nowait()
                except queue.Empty:
                    return
                if not _run_one(m, f, lock, times):
                    with lock:
                        bad.append(m)
        threads = [threading.Thread(target=worker) for _ in range(max(1, min(n, len(mods))))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        f.write("DONE\n")
    try:
        TIMES.write_text(json.dumps(times, indent=1, sort_keys=True), encoding="utf-8")
    except OSError:
        pass
    return bad


def par(n: int, out_dir: pathlib.Path, mods: list[str] | None = None) -> int:
    """The modules (all by default) through one queue of n workers (each module still in its own process); the
    failed ones re-run ALONE without the parallel load (rerun.txt; a pass there = a hiccup of the parallel run);
    summary; ALL OK -> tests/.last_green (the base of `affected`)."""
    t0 = time.time()
    mods = modules() if mods is None else mods
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("res*.txt"):
        old.unlink()
    if not mods:
        print("nothing to run")
        return 0
    print(f"{len(mods)} modules, {min(n, len(mods))} workers")
    bad = run_queue(mods, n, out_dir / "res1.txt")
    print(f"parallel: {time.time() - t0:.0f}s")
    rc = 0
    if bad:
        print("re-run alone: " + ", ".join(bad))
        shard = out_dir / "shard_rerun.txt"
        shard.write_text("\n".join(bad) + "\n", encoding="utf-8")
        rc = run(shard, out_dir / "rerun.txt")
        print((out_dir / "rerun.txt").read_text(encoding="utf-8"))
    summary(out_dir)
    print(f"total: {time.time() - t0:.0f}s; {'ALL OK' if rc == 0 else 'REAL FAILURES'}"
          + (" (after the re-run alone)" if bad else ""))
    if rc == 0 and len(mods) == len(modules()):
        GREEN.write_text(time.strftime("%Y-%m-%d %H:%M:%S") + "\n", encoding="utf-8")
    elif rc == 0:                                 # an affected run: green for what changed until now
        GREEN.write_text(time.strftime("%Y-%m-%d %H:%M:%S") + " affected\n", encoding="utf-8")
    return rc


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "split":
        split(int(argv[1]), pathlib.Path(argv[2]))
        return 0
    if len(argv) == 3 and argv[0] == "run":
        return run(pathlib.Path(argv[1]), pathlib.Path(argv[2]))
    if len(argv) == 2 and argv[0] == "summary":
        return summary(pathlib.Path(argv[1]))
    if len(argv) in (2, 3) and argv[0] == "par":
        return par(int(argv[1]) if len(argv) == 3 else workers(), pathlib.Path(argv[-1]))
    if len(argv) >= 2 and argv[0] in ("affected", "which"):
        files = [pathlib.Path(a) if pathlib.Path(a).is_absolute() else ROOT / a
                 for a in (argv[2:] if argv[0] == "affected" else argv[1:])]
        changed = files or changed_since_green()
        mods = affected_modules(changed)
        print(f"changed: {len(changed)} files -> {len(mods)} test modules: {', '.join(mods) or '-'}")
        if argv[0] == "which":
            return 0
        return par(workers(), pathlib.Path(argv[1]), mods)
    if argv == ["which"]:
        mods = affected_modules(changed_since_green())
        print(f"{len(mods)} test modules: {', '.join(mods) or '-'}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
