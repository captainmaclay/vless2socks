"""Sandbox: the Backup tab (same op names and reply shapes as host_web/backup.py).

Everything lives in state["backup"]: a fake folder path, the demo password (never returned), demo snapshots
(name, size, time, the password they were made with, how many proxies they hold). No files are read or written,
the shared demo nodes are not touched (restore / wipe are mocks: other tabs' tests run on the same sandbox).
Uploaded bytes are only checked for the HBAK header; the password check uses the "PWD:<password>" marker that
mock exports put after the header (a real .hbak never matches - its password is unknown to the mock).
"""

from __future__ import annotations

import base64
import hashlib
import time

from main_ui.ctx import HostError
from main_ui.sandbox import sb_op

DEFAULT_DIR = r"C:\Users\demo\Documents\VlessBackups"
MAGIC = b"HBAK\x01"


def _fp(pwd: str) -> str:
    if not pwd:
        return ""
    d = hashlib.sha256(pwd.encode("utf-8")).hexdigest()
    return f"{d[:4]} {d[4:8]} {d[8:12]} {d[12:16]}".upper()


def seed() -> dict:
    files = []
    for i, (stamp, size, count) in enumerate([("20261112_090000", 41.2, 8), ("20261113_090000", 41.6, 8),
                                               ("20261114_090000", 42.0, 8)]):
        files.append({"dir": DEFAULT_DIR, "filename": f"vless2socks_backup_{stamp}.hbak", "size_kb": size,
                      "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.strptime(stamp, "%Y%m%d_%H%M%S")),
                      "_pwd": "demo", "_count": count})
    return {"dir": DEFAULT_DIR, "auto_enabled": False, "interval_hours": 24.0,
            "last_backup_time": "2026-11-14 09:00:00", "_pwd": "demo", "files": files, "_n": 0}


def _st(state: dict) -> dict:
    return state.setdefault("backup", seed())


def _public(b: dict) -> dict:
    return {"dir": b["dir"], "default_dir": DEFAULT_DIR, "auto_enabled": b["auto_enabled"],
            "interval_hours": b["interval_hours"], "last_backup_time": b["last_backup_time"],
            "has_password": bool(b["_pwd"]), "fingerprint": _fp(b["_pwd"])}


def _norm(d: str) -> str:
    return str(d or "").strip().rstrip("\\/").lower()


def _password(b: dict, args: dict) -> str:
    pwd = str(args.get("password") or "").strip() or b["_pwd"]
    if not pwd:
        raise HostError("Нет сохранённого мастер-пароля: введите пароль", "need_password")
    return pwd


@sb_op("backup.get")
def backup_get(state, args):
    return _public(_st(state))


@sb_op("backup.set")
def backup_set(state, args):
    b = _st(state)
    if "interval_hours" in args:
        try:
            h = float(args["interval_hours"])
        except (TypeError, ValueError):
            raise HostError("Интервал - число часов больше 0", "bad_args")
        if not h > 0:
            raise HostError("Интервал - число часов больше 0", "bad_args")
        b["interval_hours"] = h
    if "dir" in args:
        d = str(args["dir"] or "").strip()
        if not d:
            raise HostError("Укажите папку для бэкапов", "bad_args")
        b["dir"] = d
    if "auto_enabled" in args:
        b["auto_enabled"] = bool(args["auto_enabled"])
    return _public(b)


@sb_op("backup.set_password")
def backup_set_password(state, args):
    pwd = str(args.get("password") or "").strip()
    if not pwd:
        raise HostError("Введите пароль перед сохранением", "bad_args")
    b = _st(state)
    b["_pwd"] = pwd
    return {"has_password": True, "fingerprint": _fp(pwd)}


@sb_op("backup.list")
def backup_list(state, args):
    b = _st(state)
    d = str(args.get("dir") or "").strip() or b["dir"]
    items = [{"filename": f["filename"], "path": f["dir"].rstrip("\\") + "\\" + f["filename"],
              "size_kb": f["size_kb"], "modified": f["modified"]}
             for f in b["files"] if _norm(f["dir"]) == _norm(d)]
    items.sort(key=lambda x: (x["modified"], x["filename"]), reverse=True)
    return {"dir": d, "items": items}


@sb_op("backup.export")
def backup_export(state, args):
    b = _st(state)
    pwd = _password(b, args)
    d = str(args.get("dir") or "").strip() or b["dir"]
    b["_n"] += 1
    now = time.time() + b["_n"]                         # distinct names even within one second
    name = time.strftime("vless2socks_backup_%Y%m%d_%H%M%S.hbak", time.localtime(now))
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    count = len(state.get("nodes") or [])
    b["files"].append({"dir": d, "filename": name, "size_kb": 42.4, "modified": stamp, "_pwd": pwd,
                       "_count": count})
    b["last_backup_time"] = stamp
    return {"path": d.rstrip("\\") + "\\" + name, "filename": name, "last_backup_time": stamp}


def _bad() -> HostError:
    return HostError("Не удалось расшифровать файл. Неверный мастер-пароль или файл повреждён.", "bad_password")


@sb_op("backup.restore")
def backup_restore(state, args):
    b = _st(state)
    path = str(args.get("path") or "").strip()
    if not path:
        raise HostError("Укажите файл .hbak", "bad_args")
    pwd = _password(b, args)
    if args.get("data_b64") is not None:                # an upload: only the header is looked at
        try:
            data = base64.b64decode(str(args["data_b64"]))
        except ValueError:
            raise _bad()
        if not data.startswith(MAGIC):
            raise HostError("Не удалось расшифровать файл. Неверный мастер-пароль или файл повреждён. "
                            "(Invalid magic header: not a valid .hbak snapshot)", "bad_password")
        marker = data[len(MAGIC):].split(b"\n", 1)[0]
        if marker != b"PWD:" + pwd.encode("utf-8"):
            raise _bad()
        return {"count": len(state.get("nodes") or []), "warnings": [], "mock": True}
    f = next((f for f in b["files"]
              if _norm(f["dir"].rstrip("\\") + "\\" + f["filename"]) == _norm(path)), None)
    if f is None:
        raise HostError(f"Файл не найден: {path}", "not_found")
    if f["_pwd"] != pwd:
        raise _bad()
    return {"count": f["_count"], "warnings": []}


@sb_op("backup.wipe")
def backup_wipe(state, args):
    if str(args.get("confirm") or "") != "DELETE":
        raise HostError("Для сброса введите слово DELETE", "bad_args")
    b = _st(state)
    b["_pwd"] = ""
    return {"wiped": True, **_public(b)}


@sb_op("backup.sandbox")
def backup_sandbox(state, args):
    """Mock control: {reset: true} -> this tab's demo state only (other tabs' tests share the sandbox)."""
    if args.get("reset"):
        state["backup"] = seed()
    return _public(_st(state))
