"""IP history of the proxies (SYSTEM_PROFILE_SPEC.md 16).

ip_history.json, next to instances.json, is part of the .hbak backups. Per proxy (key: its port,
the node's identity, spec 2) it keeps:

- ``last_ip`` / ``last_country`` / ``last_flag`` - the last IP a check confirmed;
- ``last_ok_at`` - when a check last confirmed it ("date of the last IP update");
- ``ip_since`` - when this IP was first confirmed in an unbroken run of checks that all saw it
  (a check that saw another IP starts a new run; failed checks do not break it);
- ``records`` - the connection history of the last RETENTION_DAYS days: consecutive checks with the
  same outcome (ok + IP, or failure) are merged into one record {from, to, n, ok, ip, country, error}.

Days confirmed and unchanged = whole days between ``ip_since`` and ``last_ok_at``.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

from vless2socks.paths import APP_DIR

STORE_FILE = APP_DIR / "ip_history.json"
VERSION = 1
RETENTION_DAYS = 60
DAY = 86400

_lock = threading.Lock()
_cache: Optional[dict] = None
_cache_path: Optional[str] = None


def empty() -> dict:
    return {"version": VERSION, "proxies": {}}


def load() -> dict:
    """The store (a copy). Missing or unreadable file -> empty store (history is not critical data)."""
    global _cache, _cache_path
    with _lock:
        path = str(STORE_FILE)
        if _cache is None or _cache_path != path:
            data = empty()
            try:
                with open(STORE_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict) and isinstance(raw.get("proxies"), dict):
                    data = raw
            except (OSError, ValueError):
                pass
            _cache, _cache_path = data, path
        return json.loads(json.dumps(_cache))


def reload() -> None:
    """Forget the cached store (after a restore from a backup)."""
    global _cache
    with _lock:
        _cache = None


def _save_locked(data: dict) -> None:
    tmp = Path(str(STORE_FILE) + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STORE_FILE)


def _prune(entry: dict, now: float) -> None:
    horizon = now - RETENTION_DAYS * DAY
    entry["records"] = [r for r in entry.get("records", []) if r.get("to", 0) >= horizon]


def record(port: int, ok: bool, ip: str = "", country: str = "", flag: str = "", error: str = "",
           name: str = "", now: Optional[float] = None) -> dict:
    """Add one IP check of the proxy on `port`; returns its updated entry (a copy)."""
    global _cache, _cache_path
    now = time.time() if now is None else now
    ip = (ip or "").strip()
    ok = bool(ok and ip)
    with _lock:
        if _cache is None or _cache_path != str(STORE_FILE):
            _cache_path = str(STORE_FILE)
            try:
                with open(STORE_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                _cache = raw if isinstance(raw, dict) and isinstance(raw.get("proxies"), dict) else empty()
            except (OSError, ValueError):
                _cache = empty()
        entry = _cache["proxies"].setdefault(str(port), {"records": []})
        if name:
            entry["name"] = name
        if ok:
            if entry.get("last_ip") != ip:
                entry["ip_since"] = now
            entry.update(last_ip=ip, last_ok_at=now)
            if country:
                entry["last_country"] = country
            if flag:
                entry["last_flag"] = flag
        records = entry.setdefault("records", [])
        last = records[-1] if records else None
        if last and bool(last.get("ok")) == ok and (last.get("ip", "") == ip if ok else True):
            last["to"] = now
            last["n"] = int(last.get("n", 1)) + 1
            if not ok and error:
                last["error"] = error[:200]
        else:
            rec: dict[str, Any] = {"from": now, "to": now, "n": 1, "ok": ok}
            if ok:
                rec.update(ip=ip, country=country or "")
            else:
                rec["error"] = (error or "no answer")[:200]
            records.append(rec)
        _prune(entry, now)
        try:
            _save_locked(_cache)
        except OSError:
            pass
        return json.loads(json.dumps(entry))


def entry(port: int) -> dict:
    """The proxy's entry (a copy of that entry only - the Overview asks for every card), {} if never checked."""
    if _cache is None or _cache_path != str(STORE_FILE):
        load()
    with _lock:
        e = (_cache or empty())["proxies"].get(str(port))
        return json.loads(json.dumps(e)) if e else {}


def stable_days(e: dict) -> int:
    """Whole days the last IP has been confirmed and unchanged."""
    if not e.get("last_ip") or not e.get("ip_since") or not e.get("last_ok_at"):
        return 0
    return max(0, int((e["last_ok_at"] - e["ip_since"]) // DAY))


def history(port: int, now: Optional[float] = None) -> list[dict]:
    """Records of the last RETENTION_DAYS days, newest first."""
    now = time.time() if now is None else now
    horizon = now - RETENTION_DAYS * DAY
    return sorted((r for r in entry(port).get("records", []) if r.get("to", 0) >= horizon),
                  key=lambda r: r.get("to", 0), reverse=True)
