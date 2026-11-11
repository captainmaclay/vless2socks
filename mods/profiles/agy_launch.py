#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity CLI (agy) of SystemProfile N in a console (SYSTEM_PROFILE_SPEC.md 18.3): the "agy" button of the
profiles console starts it in a new console window.

    python mods/profiles/agy_launch.py --profile N [agy args...]

1. The classic IP check of the pinned SystemProxy (verify_and_notify.py, toast; failure -> [BLOCKED]).
2. No other agy and no Antigravity desktop app may run: agy keeps its Google sign-in in ONE Windows credential
   (Credential Manager "gemini:antigravity") shared by every agy and the desktop app, so only one may use it.
3. The sign-in of profile N goes into that credential for the session: the credential found there (the desktop
   app's) is saved aside, profile N's own (DPAPI-encrypted in .agy-N) is put in; after agy exits profile N's
   sign-in is saved back and the desktop app's restored. A session cut short (console closed) is repaired at the
   next start (state.json names the profile whose sign-in is in the credential).
4. agy runs only through 127.0.0.1:P (HTTP(S)_PROXY / ALL_PROXY), USERPROFILE = %USERPROFILE%\\.agy-N (its own
   ~/.gemini), in C:\\Vendor-C-Profiles\\Agy-Profile-N. The first sign-in uses the copy-the-link flow: open the
   link in "◎ Chrome" of the profile (same IP), paste the code back.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

MOD_DIR = Path(__file__).resolve().parent
APP_DIR = MOD_DIR.parent.parent
for _p in (str(APP_DIR), str(MOD_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import system_profiles as sp  # noqa: E402

CRED_TARGET = "gemini:antigravity"
AGY_EXE = Path(os.environ.get("LOCALAPPDATA") or (sp.USER_HOME / "AppData" / "Local")) / "agy" / "bin" / "agy.exe"
STATE_DIR = sp.USER_HOME / ".agy-profiles"          # desktop.bin (the desktop app's sign-in), state.json
SLOT_NAME = "vless2socks-signin.bin"                 # in .agy-N: profile N's sign-in, DPAPI
VERIFY = APP_DIR / "new_claude" / "verify_and_notify.py"
OTHERS = ("agy.exe", "antigravity.exe")              # anything that reads / writes the shared credential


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


def begin(pid: int, cred: Cred) -> bool:
    """Put profile N's sign-in into the shared credential. True = it has one, False = first sign-in."""
    cur = cred.read()
    st = read_state()
    if st.get("active") is not None:                   # an earlier session was cut short: cur is that profile's,
        if cur is not None and not same(cur, load_slot(None)):     # unless the desktop app wrote its own since
            save_slot(int(st["active"]), cur)
    else:                                                # cur is the desktop app's (or nobody's)
        save_slot(None, cur)
    write_state({"active": int(pid), "at": int(time.time())})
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
    env["ANTIGRAVITY_REMOTE_OOB_AUTH"] = "1"
    for k in ("CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR"):
        env.pop(k, None)
    return env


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
    try:
        port = sp.port_of_profile(pid)
    except Exception as e:
        return blocked(f"Profile-{pid}: {e}")
    if not AGY_EXE.exists():
        return blocked(f"нет {AGY_EXE} (установка: https://antigravity.google/cli/install.ps1)")
    if verify_ip(pid, port) != 0:
        return blocked("IP verification failed. Launch aborted to prevent leak!")
    others = running_others()
    if others:
        print("Запущены другие agy / Antigravity (у них общий вход Google с этим agy): " + ", ".join(others))
        print("Чтобы убить другие agy - нажми любую кнопку или подожди 5 сек (Ctrl+C - отмена)")
        try:
            wait_key_or_timeout(5)
        except KeyboardInterrupt:
            return blocked("отменено - другие agy не тронуты")
        left = kill_others(others)
        if left:
            return blocked("не удалось завершить: " + ", ".join(left))
        print("Другие agy / Antigravity завершены.")
        wait_session_handback()
    workdir = sp.agy_workdir(pid)
    workdir.mkdir(parents=True, exist_ok=True)
    sp.agy_home(pid).mkdir(parents=True, exist_ok=True)
    cred = Cred()
    signed_in = begin(pid, cred)
    try:
        if not signed_in:
            print(f"Первый вход agy для Profile-{pid}: откройте ссылку, которую покажет agy, в «◎ Chrome» этого "
                  f"профиля (IP узла :{port}), войдите почтой профиля и вставьте код сюда.\n"
                  "Если вдруг откроется обычный браузер Windows - закройте его, не входите.")
        rc = subprocess.call([str(AGY_EXE), *extra], cwd=str(workdir), env=agy_env(pid, port))
    finally:
        for _ in range(10):                              # agy's children may hold the credential a moment
            if not running_others():
                break
            time.sleep(0.5)
        end(pid, cred)
    left = running_others()
    if left:
        print(f"[WARN] после выхода ещё работают: {', '.join(left)}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
