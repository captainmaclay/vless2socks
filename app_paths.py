"""Where a program lives: the path of an application's .exe (the page "Приложения цепочки" of the mods apps and
chains, 13.11.2026).

Pure: no Tk. `resolve(exe, stored)` tries, cheapest first:
  1. the stored path (apps_model "path": the .exe picked in the file dialog) - when the file is still there;
  2. a running process of that .exe (Toolhelp snapshot + QueryFullProcessImageNameW, no psutil);
  3. "App Paths" of the registry (HKCU, HKLM);
  4. the usual install folders: %LOCALAPPDATA%\\<name>[\\app-*], %LOCALAPPDATA%\\Programs\\*, %APPDATA%\\<name>,
     Program Files (x86)\\* - one level deep, newest "app-*" first (Discord, Slack...).
A stored path whose file is gone is still returned (source "stored", exists False) when nothing else is found.

`PathResolver` keeps all of that off the Tk thread: request(key, exe, stored) queues the work for a small pool of
daemon threads, on_done(key, Found) is called from a worker (the caller marshals it to Tk - the pages put it in their
_ui queue); a key already queued or answered is not asked again (cached until forget()).
"""

from __future__ import annotations

import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

SOURCE_STORED = "stored"
SOURCE_RUNNING = "running"
SOURCE_REGISTRY = "registry"
SOURCE_FOLDER = "folder"
RUNNING_TTL_S = 5.0                      # one process snapshot serves every request of a page opening


@dataclass(frozen=True)
class Found:
    path: str = ""
    source: str = ""                     # SOURCE_* or "" (not found)
    exists: bool = False


NOT_FOUND = Found()


# ── running processes ──
_running_lock = threading.Lock()
_running_cache: tuple[float, dict] = (-1e18, {})


def _snapshot() -> dict:
    """{exe name in lower case: [pid, ...]} of the running processes ({} off Windows / on error)."""
    if sys.platform != "win32":
        return {}
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    out: dict = {}
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if snap in (None, wintypes.HANDLE(-1).value):
            return {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out.setdefault(entry.szExeFile.lower(), []).append(int(entry.th32ProcessID))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
    except (OSError, AttributeError):
        return {}
    return out


def _image_path(pid: int) -> str:
    """Full path of the .exe of a live process ("" when it cannot be read: gone, another user's elevated one)."""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(0x1000, False, int(pid))         # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            return buf.value
        finally:
            k32.CloseHandle(handle)
    except (OSError, AttributeError):
        return ""


def running_path(exe: str, snapshot: Optional[Callable[[], dict]] = None,
                 image_path: Optional[Callable[[int], str]] = None) -> str:
    """Path of a running process of `exe` ("" - none runs / none readable). The snapshot is shared for
    RUNNING_TTL_S (a page asks for every row at once)."""
    global _running_cache
    if snapshot is None:
        with _running_lock:
            at, procs = _running_cache
            if time.monotonic() - at > RUNNING_TTL_S:
                procs = _snapshot()
                _running_cache = (time.monotonic(), procs)
    else:
        procs = snapshot()
    for pid in procs.get(exe.lower(), []):
        path = (image_path or _image_path)(pid)
        if path:
            return path
    return ""


# ── registry, folders ──
def registry_path(exe: str) -> str:
    """HKCU / HKLM ...\\App Paths\\<exe> (default value) when that file exists."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg
    except ImportError:
        return ""
    sub = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, sub) as key:
                value, _kind = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        path = os.path.expandvars(str(value or "").strip().strip('"'))
        if path and Path(path).is_file():
            return path
    return ""


def _roots(env: Optional[dict] = None) -> dict:
    env = os.environ if env is None else env
    return {k: env.get(k, "") for k in ("LOCALAPPDATA", "APPDATA", "ProgramFiles", "ProgramFiles(x86)")}


def folder_candidates(exe: str, env: Optional[dict] = None) -> list[Path]:
    """Where installers usually put a program, in the order they are tried (only existing folders are listed)."""
    stem = Path(exe).stem
    r = _roots(env)
    out: list[Path] = []
    local, roaming = r["LOCALAPPDATA"], r["APPDATA"]
    if local:
        base = Path(local) / stem
        out.append(base / exe)
        try:                                      # Squirrel installers: <name>\app-1.0.9xxx\<exe>, newest first
            apps = sorted((d for d in base.glob("app-*") if d.is_dir()), key=lambda d: d.stat().st_mtime,
                          reverse=True)
        except OSError:
            apps = []
        out.extend(d / exe for d in apps)
        out.append(Path(local) / "Programs" / stem / exe)
    if roaming:
        out.append(Path(roaming) / stem / exe)
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        if r[key]:
            out.append(Path(r[key]) / stem / exe)
    # one level deep under the per-user and the machine program folders (the folder name differs from the .exe)
    for parent in [Path(local) / "Programs" if local else None,
                   Path(r["ProgramFiles"]) if r["ProgramFiles"] else None,
                   Path(r["ProgramFiles(x86)"]) if r["ProgramFiles(x86)"] else None]:
        if parent is None:
            continue
        try:
            out.extend(d / exe for d in parent.iterdir() if d.is_dir())
        except OSError:
            pass
    return out


def folder_path(exe: str, env: Optional[dict] = None) -> str:
    for cand in folder_candidates(exe, env):
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return ""


def resolve(exe: str, stored: str = "", *, running: Optional[Callable[[str], str]] = None,
            registry: Optional[Callable[[str], str]] = None,
            folders: Optional[Callable[[str], str]] = None) -> Found:
    """The path of `exe` (see the module doc). Never raises."""
    exe = str(exe or "").strip()
    if not exe:
        return NOT_FOUND
    stored = str(stored or "").strip()
    try:
        if stored and Path(stored).is_file():
            return Found(stored, SOURCE_STORED, True)
    except OSError:
        pass
    for source, fn in ((SOURCE_RUNNING, running or running_path), (SOURCE_REGISTRY, registry or registry_path),
                       (SOURCE_FOLDER, folders or folder_path)):
        try:
            path = fn(exe)
        except Exception:
            path = ""
        if path:
            return Found(str(path), source, True)
    if stored:
        return Found(stored, SOURCE_STORED, False)
    return NOT_FOUND


class PathResolver:
    """resolve() in daemon worker threads; on_done(key, Found) from a worker. A key is resolved once (cache) until
    forget(key) / forget()."""

    def __init__(self, on_done: Callable[[str, Found], None], resolve_fn: Callable[..., Found] = resolve,
                 workers: int = 2, spawn: Optional[Callable[[Callable[[], None]], None]] = None) -> None:
        self.on_done = on_done
        self.resolve_fn = resolve_fn
        self._lock = threading.Lock()
        self._cache: dict[str, Found] = {}
        self._asked: dict[str, tuple] = {}
        self._pool: Optional[ThreadPoolExecutor] = None
        self._workers = max(1, int(workers))
        self._spawn = spawn                      # tests: run inline

    def cached(self, key: str) -> Optional[Found]:
        with self._lock:
            return self._cache.get(key)

    def request(self, key: str, exe: str, stored: str = "") -> Optional[Found]:
        """The cached answer at once (None - asked, the answer comes through on_done)."""
        args = (str(exe or ""), str(stored or ""))
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None and self._asked.get(key) == args:
                return hit
            if self._asked.get(key) == args:
                return None                      # already on its way
            self._asked[key] = args
        job = lambda: self._run(key, args)
        if self._spawn is not None:
            self._spawn(job)
        else:
            with self._lock:
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=self._workers, thread_name_prefix="app-paths")
                pool = self._pool
            pool.submit(job)
        return None

    def _run(self, key: str, args: tuple) -> None:
        try:
            found = self.resolve_fn(args[0], args[1])
        except Exception:
            found = NOT_FOUND
        with self._lock:
            if self._asked.get(key) != args:     # asked again with other data meanwhile: that answer counts
                return
            self._cache[key] = found
        try:
            self.on_done(key, found)
        except Exception:
            pass

    def forget(self, key: Optional[str] = None) -> None:
        with self._lock:
            if key is None:
                self._cache.clear()
                self._asked.clear()
            else:
                self._cache.pop(key, None)
                self._asked.pop(key, None)

    def close(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
