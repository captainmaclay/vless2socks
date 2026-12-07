#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity CLI (agy) of SystemProfile N in a console (SYSTEM_PROFILE_SPEC.md 18.3): the "agy" button of the
profiles console starts it in a new console window.

    python mods/profiles/agy_launch.py --profile N [agy args...]

1. The classic IP check of the pinned SystemProxy (verify_and_notify.py, toast; failure -> [BLOCKED]).
2. No other agy and no Antigravity desktop app may run: agy keeps its Google sign-in in ONE Windows credential
   (Credential Manager "gemini:antigravity") shared by every agy and the desktop app, so only one may use it.
   Exception - a second chat of the SAME profile (19.11.2026): the credential already holds profile N's sign-in
   (state.json "active" = N with live "holders"), so this launcher joins - kills nothing, swaps nothing, adds itself
   to "holders"; on exit only the last holder gives the credential back (step 3), the others just save the token.
3. The sign-in of profile N goes into that credential for the session: the credential found there (the desktop
   app's) is saved aside, profile N's own (DPAPI-encrypted in .agy-N) is put in; after agy exits profile N's
   sign-in is saved back and the desktop app's restored. A session cut short (console closed) is repaired at the
   next start (state.json names the profile whose sign-in is in the credential).
4. agy runs only through 127.0.0.1:P (HTTP(S)_PROXY / ALL_PROXY), USERPROFILE = %USERPROFILE%\\.agy-N (its own
   ~/.gemini), in C:\\Vendor-C-Profiles\\Agy-Profile-N. The first sign-in uses the copy-the-link flow: open the
   link in "◎ Chrome" of the profile (same IP), paste the code back.
5. agy fell (exit code != 0, not closed by another agy launch) -> restarted after 5 s with the same conversation
   (--conversation <id> of the main session, else --continue), at most 3 times in 10 min (18.11.2026). Every exit
   goes to .agy-N\\vless2socks-launcher.log. The button runs this launcher in a herdr pane (agy_herdr.py).
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

MOD_DIR = Path(__file__).resolve().parent
_FALLBACK_APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else MOD_DIR.parent.parent
if str(_FALLBACK_APP_DIR) not in sys.path:
    sys.path.append(str(_FALLBACK_APP_DIR))
if str(MOD_DIR) in sys.path:
    sys.path.remove(str(MOD_DIR))
sys.path.insert(0, str(MOD_DIR))

try:
    from vless2socks.paths import APP_DIR  # noqa: E402
except ImportError:
    APP_DIR = _FALLBACK_APP_DIR
if str(APP_DIR) not in sys.path:
    sys.path.insert(1, str(APP_DIR))

import system_profiles as sp  # noqa: E402
import agy_herdr  # noqa: E402

CRED_TARGET = "gemini:antigravity"
AGY_EXE = Path(os.environ.get("LOCALAPPDATA") or (sp.USER_HOME / "AppData" / "Local")) / "agy" / "bin" / "agy.exe"
STATE_DIR = sp.USER_HOME / ".agy-profiles"          # desktop.bin (the desktop app's sign-in), state.json
SLOT_NAME = "vless2socks-signin.bin"                 # in .agy-N: profile N's sign-in, DPAPI
_PRIMARY_VERIFY = APP_DIR / "new_claude" / "verify_and_notify.py"
_BUNDLED_VERIFY = MOD_DIR / "verify_and_notify.py"
VERIFY = _PRIMARY_VERIFY if _PRIMARY_VERIFY.exists() else (
    _BUNDLED_VERIFY if _BUNDLED_VERIFY.exists() else _PRIMARY_VERIFY
)
SKILLS_REPO = Path(r"C:\myFiles\mainSkill-claude")   # Gemini skills + hooks.json auto-deploy (SPEC 18.3)
BYPASS = "--dangerously-skip-permissions"            # bypass-permissions always on (SPEC 18.3, 12.11.2026)
EFFORT = ("--effort", "high")                        # reasoning effort high by default (SPEC 18.3, 12.11.2026)
OTHERS = ("agy.exe", "antigravity.exe")              # anything that reads / writes the shared credential
RESTART_MAX = 3                                      # restarts of a fallen agy within RESTART_WINDOW_S
RESTART_WINDOW_S = 600
RESTART_PAUSE_S = 5
LOG_NAME = "vless2socks-launcher.log"                # in .agy-N: start / exit / restart of every session
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


# ── Windows: Credential Manager and DPAPI (ctypes; tests replace Cred / protect / unprotect) ──

class Cred:
    """The generic credential CRED_TARGET as a record {"user", "blob" (base64), "persist", "comment"}."""

    def __init__(self, target: str = CRED_TARGET):
        self.target = target

    @staticmethod
    def _api():
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                        ("Comment", wintypes.LPWSTR), ("LastWritten", FILETIME),
                        ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
                        ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
                        ("UserName", wintypes.LPWSTR)]
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
        adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
        adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        adv.CredFree.argtypes = [ctypes.c_void_p]
        return ctypes, CREDENTIAL, adv

    def read(self) -> Optional[dict[str, Any]]:
        ctypes, CREDENTIAL, adv = self._api()
        p = ctypes.POINTER(CREDENTIAL)()
        if not adv.CredReadW(self.target, 1, 0, ctypes.byref(p)):
            err = ctypes.get_last_error()
            if err == 1168:                              # ERROR_NOT_FOUND
                return None
            raise OSError(err, f"CredRead {self.target}")
        try:
            c = p.contents
            blob = bytes(c.CredentialBlob[:c.CredentialBlobSize]) if c.CredentialBlobSize else b""
            return {"user": c.UserName or "", "blob": base64.b64encode(blob).decode(), "persist": int(c.Persist),
                    "comment": c.Comment or ""}
        finally:
            adv.CredFree(p)

    def write(self, rec: dict[str, Any]) -> None:
        ctypes, CREDENTIAL, adv = self._api()
        blob = base64.b64decode(rec["blob"])
        buf = (ctypes.c_ubyte * max(1, len(blob))).from_buffer_copy(blob or b"\0")
        c = CREDENTIAL(Type=1, TargetName=self.target, Comment=rec.get("comment") or None,
                       CredentialBlobSize=len(blob), CredentialBlob=ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)),
                       Persist=int(rec.get("persist") or 2), UserName=rec.get("user") or None)
        if not adv.CredWriteW(ctypes.byref(c), 0):
            raise OSError(ctypes.get_last_error(), f"CredWrite {self.target}")

    def delete(self) -> None:
        ctypes, _C, adv = self._api()
        if not adv.CredDeleteW(self.target, 1, 0):
            err = ctypes.get_last_error()
            if err != 1168:
                raise OSError(err, f"CredDelete {self.target}")


def _dpapi(data: bytes, encrypt: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    src = ctypes.create_string_buffer(data, len(data))
    inp = BLOB(len(data), ctypes.cast(src, ctypes.POINTER(ctypes.c_char)))
    out = BLOB()
    fn = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    if not fn(ctypes.byref(inp), None, None, None, None, 0x1, ctypes.byref(out)):     # 0x1 = UI_FORBIDDEN
        raise OSError(ctypes.get_last_error(), "CryptProtectData" if encrypt else "CryptUnprotectData")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def protect(data: bytes) -> bytes:
    return _dpapi(data, True)


def unprotect(data: bytes) -> bytes:
    return _dpapi(data, False)


# ── saved sign-ins ──

def slot_path(pid: Optional[int]) -> Path:
    """Where a sign-in is kept: profile N -> .agy-N, None -> the desktop app's (STATE_DIR)."""
    return STATE_DIR / "desktop.bin" if pid is None else sp.agy_home(pid) / SLOT_NAME


def save_slot(pid: Optional[int], rec: Optional[dict[str, Any]]) -> None:
    path = slot_path(pid)
    if rec is None:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(protect(json.dumps(rec).encode("utf-8")))
    os.replace(tmp, path)


def load_slot(pid: Optional[int]) -> Optional[dict[str, Any]]:
    path = slot_path(pid)
    if not path.exists():
        return None
    return json.loads(unprotect(path.read_bytes()).decode("utf-8"))


def same(a: Optional[dict[str, Any]], b: Optional[dict[str, Any]]) -> bool:
    return a is not None and b is not None and a.get("blob") == b.get("blob")


def read_state() -> dict[str, Any]:
    try:
        return json.loads((STATE_DIR / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(state: Optional[dict[str, Any]]) -> None:
    path = STATE_DIR / "state.json"
    if state is None:
        if path.exists():
            path.unlink()
        return
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")


class state_lock:
    """Exclusive lock on STATE_DIR/state.lock around every read-modify-write of state.json and the credential
    (two launchers of one profile start / exit at the same time)."""

    def __init__(self, timeout_s: float = 30.0):
        self.timeout_s = timeout_s
        self._f = None

    def __enter__(self):
        import msvcrt
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._f = open(STATE_DIR / "state.lock", "a+b")
        for _ in range(int(self.timeout_s * 10)):
            try:
                self._f.seek(0)
                msvcrt.locking(self._f.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                time.sleep(0.1)
        self._f.close()
        raise TimeoutError("state.lock занят другим лаунчером agy")

    def __exit__(self, *exc):
        import msvcrt
        try:
            self._f.seek(0)
            msvcrt.locking(self._f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self._f.close()
        return False


def me_marker() -> dict[str, int]:
    return agy_herdr.process_marker(os.getpid())


def live_holders(st: dict[str, Any], alive: Callable[[Optional[dict]], bool] = None) -> list[dict]:
    """state.json "holders" (launchers whose agy uses the credential now) without dead ones."""
    alive = alive or agy_herdr.marker_alive
    return [h for h in (st.get("holders") or []) if isinstance(h, dict) and alive(h)]


def try_join(pid: int, me: dict, alive: Callable[[Optional[dict]], bool] = None) -> bool:
    """A chat of profile N is already running with N's sign-in in the credential: join it (call under state_lock)."""
    st = read_state()
    if st.get("active") is None or int(st["active"]) != int(pid):
        return False
    holders = [h for h in live_holders(st, alive) if h.get("pid") != me.get("pid")]
    if not holders:
        return False
    st["holders"] = holders + [me]
    write_state(st)
    return True


def leave(pid: int, me: dict, cred: Cred, alive: Callable[[Optional[dict]], bool] = None) -> bool:
    """Drop this launcher from "holders" (call under state_lock). True = it was the last one: the caller gives the
    credential back (end). Others are still running: keep the credential, save the current token to .agy-N."""
    st = read_state()
    if st.get("active") is None or int(st["active"]) != int(pid):
        return True                                       # not ours any more (taken over / repaired) - end() as before
    rest = [h for h in live_holders(st, alive) if h.get("pid") != me.get("pid")]
    if not rest:
        return True
    st["holders"] = rest
    write_state(st)
    cur = cred.read()
    if cur is not None and not same(cur, load_slot(None)):
        save_slot(pid, cur)
    return False


def begin(pid: int, cred: Cred) -> bool:
    """Put profile N's sign-in into the shared credential. True = it has one, False = first sign-in."""
    cur = cred.read()
    st = read_state()
    if st.get("active") is not None:                   # an earlier session was cut short: cur is that profile's,
        if cur is not None and not same(cur, load_slot(None)):     # unless the desktop app wrote its own since
            save_slot(int(st["active"]), cur)
    else:                                                # cur is the desktop app's (or nobody's)
        save_slot(None, cur)
    write_state({"active": int(pid), "at": int(time.time()), "holders": [me_marker()]})
    mine = load_slot(pid)
    if mine is not None:
        cred.write(mine)
    else:
        cred.delete()
    return mine is not None


def end(pid: int, cred: Cred) -> None:
    """Save profile N's sign-in back to .agy-N and give the credential back to the desktop app."""
    desk = load_slot(None)
    cur = cred.read()
    if not same(cur, desk):                              # never keep the desktop app's sign-in as profile N's
        save_slot(pid, cur)
    if desk is not None:
        cred.write(desk)
    else:
        cred.delete()
    write_state(None)


# ── checks ──

def running_others(tasklist=None) -> list[str]:
    """agy / Antigravity processes now running ("name pid")."""
    try:
        out = (tasklist or (lambda: subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True,
                                                   text=True, errors="replace").stdout))()
    except OSError:
        return []
    found = []
    for line in out.splitlines():
        parts = [x.strip('"') for x in line.split('","')]
        if len(parts) > 1 and parts[0].lower() in OTHERS:
            found.append(f"{parts[0]} {parts[1]}")
    return found


def wait_key_or_timeout(seconds: int = 5, kbhit=None, getch=None, sleep=time.sleep) -> None:
    """Countdown on one line; any key ends it at once."""
    if kbhit is None:
        import msvcrt
        kbhit, getch = msvcrt.kbhit, msvcrt.getwch
    for left in range(int(seconds), 0, -1):
        print(f"\r  {left}... ", end="", flush=True)
        for _ in range(10):
            if kbhit():
                getch()
                print()
                return
            sleep(0.1)
    print()


def kill_others(found: list[str], run=subprocess.run, others=None, sleep=time.sleep) -> list[str]:
    """taskkill /T /F every "name pid" in found; wait until none is left (5 s). Returns what is still running."""
    for item in found:
        pid = item.rsplit(" ", 1)[-1]
        if pid.isdigit():
            run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True)
    left = found
    for _ in range(50):
        left = (others or running_others)()
        if not left:
            break
        sleep(0.1)
    return left


def wait_session_handback(seconds: float = 8.0, sleep=time.sleep) -> None:
    """The launcher of a killed agy gives the shared credential back in its finally (end() clears state.json):
    wait for it; a launcher killed too leaves state.json - begin() repairs that."""
    for _ in range(int(seconds * 10)):
        if not read_state():
            return
        sleep(0.1)


def agy_env(pid: int, port: int, base: Optional[dict[str, str]] = None) -> dict[str, str]:
    """agy only through the profile's node (I1), its own home, the copy-the-link sign-in."""
    env = dict(base if base is not None else os.environ)
    url = f"http://127.0.0.1:{int(port)}"
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[k] = url
        env[k.lower()] = url
    env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
    home = str(sp.agy_home(pid))
    env["USERPROFILE"] = env["HOME"] = home
    env.setdefault("KEYBRIDGE_HOME", str(sp.USER_HOME / "AppData" / "Roaming" / "keyBridge"))
    env["ANTIGRAVITY_REMOTE_OOB_AUTH"] = "1"
    for k in ("CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR"):
        env.pop(k, None)
    return env


def ensure_skills(pid: int, run=subprocess.run) -> bool:
    """Ensure Gemini skills and lifecycle hooks (.gemini/config/hooks.json) are installed in .agy-N before agy starts,
    so a brand-new Gemini profile (or one missing newly added Gemini skills) works from the very first chat."""
    deploy = SKILLS_REPO / "tools" / "deploy.py"
    if not deploy.is_file():
        return False
    home = sp.agy_home(pid)
    home.mkdir(parents=True, exist_ok=True)
    hooks = home / ".gemini" / "config" / "hooks.json"
    sdir = home / ".gemini" / "config" / "skills"
    missing: list[str] = []
    if hooks.is_file():
        try:
            man = json.loads((SKILLS_REPO / "manifest.json").read_text(encoding="utf-8"))
            missing = [m["name"] for m in man.get("skills", [])
                       if m.get("scope") == "gemini" and not (sdir / m["name"]).is_dir()]
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if not missing:
            return True
    cmd = [sys.executable, str(deploy), "--scope", "gemini", "--homes", str(home)]
    if hooks.is_file() and missing:
        cmd += ["--only", ",".join(missing)]
    env = {**os.environ, "USERPROFILE": str(sp.USER_HOME), "HOME": str(sp.USER_HOME)}
    try:
        return run(cmd, cwd=str(SKILLS_REPO), env=env, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def agy_args(extra: list[str]) -> list[str]:
    """agy always in bypass-permissions mode with effort high (decisions 12.11.2026); a flag given by hand is not
    repeated (--effort max / --effort=max wins over high); a subcommand (agy update, mcp ...) as is."""
    extra = list(extra)
    if extra and not extra[0].startswith("-"):
        return extra
    own = [] if BYPASS in extra else [BYPASS]
    if not any(a == EFFORT[0] or a.startswith(EFFORT[0] + "=") for a in extra):
        own += list(EFFORT)
    return [*own, *extra]


# ── markers, the exit log, restart of a fallen agy (18.11.2026) ──

def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
        return rec if isinstance(rec, dict) else None
    except (OSError, ValueError):
        return None


def launcher_marker(pid: int, launcher_pid: Optional[int] = None) -> Path:
    """One marker per launcher (several chats of one profile, 19.11.2026): launcher_N_<launcher pid>.json."""
    return STATE_DIR / f"launcher_{int(pid)}_{int(launcher_pid or os.getpid())}.json"


def launcher_running(pid: int, alive: Callable[[Optional[dict]], bool] = agy_herdr.marker_alive) -> bool:
    """A launcher of profile N is running now (one of its markers names a live process; launcher_N.json - the
    single marker of launchers started before 19.11.2026)."""
    paths = [STATE_DIR / f"launcher_{int(pid)}.json", *STATE_DIR.glob(f"launcher_{int(pid)}_*.json")]
    return any(alive(_read_json(p)) for p in paths)


def mark_takeover(pid: int, now: Callable[[], float] = time.time) -> None:
    """Written right before other agy are killed: their launchers must not restart them."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "takeover.json").write_text(json.dumps({"by": int(pid), "at": now()}), encoding="utf-8")


def taken_over(since: float) -> bool:
    rec = _read_json(STATE_DIR / "takeover.json")
    return bool(rec) and float(rec.get("at") or 0) >= since


def log_event(pid: int, text: str) -> None:
    try:
        with open(sp.agy_home(pid) / LOG_NAME, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} launcher {os.getpid()}: {text}\n")
    except OSError:
        pass


def session_of(pid: int, agy_pid: int, workdir: Path) -> Optional[str]:
    """The main conversation of the agy that ran as agy_pid: the usage-guard hook's titlebar_<pid>.pid, else its
    sessions.json by_cwd (the latest main session in the work folder). None - unknown (then --continue)."""
    guard = sp.agy_home(pid) / ".gemini" / "config" / "usage-guard"
    found = (_read_json(guard / f"titlebar_{int(agy_pid)}.pid") or {}).get("session")
    if not found:
        by_cwd = (_read_json(guard / "sessions.json") or {}).get("by_cwd") or {}
        key = str(workdir).lower()
        for k in (key, key.replace("\\", "/")):
            found = (by_cwd.get(k) or {}).get("session_id")
            if found:
                break
    return str(found) if found and _UUID.match(str(found)) else None


def interactive(extra: list[str]) -> bool:
    """A chat session (restartable), not a subcommand (agy update, mcp ...) or a print run (-p)."""
    if extra and not extra[0].startswith("-"):
        return False
    return not any(a in ("-p", "--print", "--prompt") or a.startswith(("--print=", "--prompt=")) for a in extra)


def resume_args(extra: list[str], conversation: Optional[str]) -> list[str]:
    """extra without an earlier --continue / -c / --conversation X, plus the resume of this conversation."""
    out: list[str] = []
    skip = False
    for a in extra:
        if skip:
            skip = False
            continue
        if a in ("--continue", "-c") or a.startswith("--conversation="):
            continue
        if a == "--conversation":
            skip = True
            continue
        out.append(a)
    return out + (["--conversation", conversation] if conversation else ["--continue"])


def restart_verdict(rc: int, started: float, history: list[float], now: float,
                    taken: Callable[[float], bool] = taken_over) -> tuple[bool, str]:
    """(restart?, why not). Not after a normal exit, not when another launch closed agy, not more than RESTART_MAX
    times in RESTART_WINDOW_S."""
    if rc == 0:
        return False, "agy завершился штатно"
    if taken(started):
        return False, "agy закрыт другим запуском agy (общий вход Google) - не перезапускаю"
    recent = [t for t in history if now - t < RESTART_WINDOW_S]
    if len(recent) >= RESTART_MAX:
        return False, f"agy падал {len(recent)} раза за {RESTART_WINDOW_S // 60} мин - больше не перезапускаю"
    return True, ""


def run_agy(pid: int, port: int, extra: list[str], workdir: Path, popen=subprocess.Popen, sleep=time.sleep,
            now: Callable[[], float] = time.time, taken: Callable[[float], bool] = taken_over,
            log: Callable[[int, str], None] = log_event) -> int:
    """agy until it ends normally; a fallen agy comes back with its conversation (see restart_verdict)."""
    args = list(extra)
    history: list[float] = []
    conv: Optional[str] = None
    while True:
        started = now()
        proc = popen([str(AGY_EXE), *agy_args(args)], cwd=str(workdir), env=agy_env(pid, port))
        log(pid, f"agy {proc.pid} started, args: {' '.join(args) or '-'}")
        try:
            rc = proc.wait()
        except KeyboardInterrupt:                        # Ctrl+C reached the launcher: agy decides itself
            rc = proc.wait()
            log(pid, f"agy {proc.pid} exited rc={rc} after Ctrl+C - no restart")
            return rc
        conv = session_of(pid, proc.pid, workdir) or conv
        log(pid, f"agy {proc.pid} exited rc={rc} conversation={conv or '?'}")
        if not interactive(args):
            return rc
        ok, why = restart_verdict(rc, started, history, now(), taken)
        if not ok:
            if rc != 0:
                print(f"\n[agy] код выхода {rc}: {why}")
                log(pid, why)
            return rc
        history.append(now())
        print(f"\n[agy] agy упал (код {rc}). Через {RESTART_PAUSE_S} с перезапуск с тем же разговором "
              f"({conv or 'последний'}); Ctrl+C - не перезапускать.")
        try:
            sleep(RESTART_PAUSE_S)
        except KeyboardInterrupt:
            log(pid, "restart cancelled by Ctrl+C")
            return rc
        if taken(started):
            log(pid, "taken over during the pause - no restart")
            return rc
        args = resume_args(args, conv)
        log(pid, f"restart {len(history)}/{RESTART_MAX} with {' '.join(args[-2:])}")


def verify_ip(pid: int, port: int, run=subprocess.call) -> int:
    return run([sys.executable, str(VERIFY), "--port", str(port), "--app", "Antigravity CLI", "--profile", str(pid)])


def blocked(msg: str) -> int:
    print(f"[BLOCKED] {msg}")
    try:
        input("Enter - закрыть ")
    except (EOFError, KeyboardInterrupt):
        pass
    return 1


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] != "--profile":
        print(__doc__)
        return 2
    pid, extra = int(argv[1]), argv[2:]
    os.system(f"title Antigravity CLI - Profile-{pid}")
    marker = launcher_marker(pid)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps(agy_herdr.process_marker(os.getpid())), encoding="utf-8")
    except OSError:
        pass
    log_event(pid, "launcher started" + (" in herdr" if os.environ.get("HERDR_ENV") == "1" else ""))
    try:
        return _main(pid, extra)
    finally:
        try:
            if (_read_json(marker) or {}).get("pid") == os.getpid():
                marker.unlink()
        except OSError:
            pass


def _main(pid: int, extra: list[str]) -> int:
    try:
        port = sp.port_of_profile(pid)
    except Exception as e:
        return blocked(f"Profile-{pid}: {e}")
    if not AGY_EXE.exists():
        return blocked(f"нет {AGY_EXE} (установка: https://antigravity.google/cli/install.ps1)")
    if verify_ip(pid, port) != 0:
        return blocked("IP verification failed. Launch aborted to prevent leak!")
    me = me_marker()
    with state_lock():
        joined = try_join(pid, me)
    if joined:
        log_event(pid, "joined: another chat of this profile is running - nothing killed")
        print(f"Ещё один чат agy Profile-{pid}: вход Google уже у этого профиля, другие чаты не трогаю.")
        return _session(pid, port, extra, me, signed_in=True)
    others = running_others()
    if others:
        print("Запущены другие agy / Antigravity (у них общий вход Google с этим agy): " + ", ".join(others))
        print("Чтобы убить другие agy - нажми любую кнопку или подожди 5 сек (Ctrl+C - отмена)")
        try:
            wait_key_or_timeout(5)
        except KeyboardInterrupt:
            return blocked("отменено - другие agy не тронуты")
        mark_takeover(pid)                               # their launchers must not restart them
        log_event(pid, "killing other agy: " + ", ".join(others))
        left = kill_others(others)
        if left:
            return blocked("не удалось завершить: " + ", ".join(left))
        print("Другие agy / Antigravity завершены.")
        wait_session_handback()
    sp.agy_home(pid).mkdir(parents=True, exist_ok=True)
    ensure_skills(pid)
    with state_lock():
        signed_in = begin(pid, Cred())
    return _session(pid, port, extra, me, signed_in)


def _session(pid: int, port: int, extra: list[str], me: dict, signed_in: bool) -> int:
    """agy of this launcher; on exit the last chat of the profile gives the credential back."""
    workdir = sp.agy_workdir(pid)
    workdir.mkdir(parents=True, exist_ok=True)
    cred = Cred()
    try:
        if not signed_in:
            print(f"Первый вход agy для Profile-{pid}: откройте ссылку, которую покажет agy, в «◎ Chrome» этого "
                  f"профиля (IP узла :{port}), войдите почтой профиля и вставьте код сюда.\n"
                  "Если вдруг откроется обычный браузер Windows - закройте его, не входите.")
        rc = run_agy(pid, port, extra, workdir)
    finally:
        with state_lock():
            last = leave(pid, me, cred)
            if last:
                for _ in range(10):                      # agy's children may hold the credential a moment
                    if not running_others():
                        break
                    time.sleep(0.5)
                end(pid, cred)
        log_event(pid, "credential given back" if last else "left, other chats of this profile keep the credential")
    if last:
        left = running_others()
        if left:
            print(f"[WARN] после выхода ещё работают: {', '.join(left)}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
