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

On-Bridge proxies (SYSTEM_PROFILE_SPEC.md 15.4) also keep the IP of the bridge they ride - the exit IP of
the bridge, i.e. the address the proxy's own VLESS server sees:

- ``bridge`` - {last_ip, last_country, last_flag, last_ok_at, port, name}: the last bridge IP a check
  confirmed, when, and through which bridge (its port and name at that time);
- ``bridge_records`` - the bridge checks of the last RETENTION_DAYS days, merged like ``records``
  (same outcome, same IP and same bridge port in a row -> one record {from, to, n, ok, ip, country, port,
  name, error});
- ``bridge_events`` - On-Bridge switched on / off and the bridge choice changed {at, event, port, strict}.

Switching On-Bridge off never removes any of this: it ages out after RETENTION_DAYS like the rest, and the
whole file travels in the .hbak backups.
"""

from __future__ import annotations

import atexit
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
#: CPU (19.11.2026): a check no longer rewrites the ~1.5 MB file at once - the writes of SAVE_DELAY s are merged into
#: one (flush(): at exit, before a backup). _disk_mtime: the file as we last read / wrote it (None - it was missing);
#: reload() keeps pending records only when nobody else wrote the file since (a restore from a backup wins).
SAVE_DELAY = 15.0
_dirty = False
_timer: Optional[threading.Timer] = None
_disk_mtime: Optional[int] = None


def _file_mtime() -> Optional[int]:
    try:
        return os.stat(STORE_FILE).st_mtime_ns
    except OSError:
        return None


def empty() -> dict:
    return {"version": VERSION, "proxies": {}}


def _clone(o: Any) -> Any:
    """Deep copy of JSON data (dicts, lists, scalars). 18.11.2026: replaces json.loads(json.dumps(...)) -
    py-spy on the live GUI showed ~27% CPU in that round trip (ip_view / bridge_view copy entries of up to
    ~160 KB on every IPC poll); this copy is 2-5x faster and gives the same result."""
    if isinstance(o, dict):
        return {k: (_clone(v) if isinstance(v, (dict, list)) else v) for k, v in o.items()}
    if isinstance(o, list):
        return [(_clone(v) if isinstance(v, (dict, list)) else v) for v in o]
    return o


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
            _note_read_locked()
        return _clone(_cache)


def _note_read_locked() -> None:
    global _disk_mtime, _dirty
    _disk_mtime, _dirty = _file_mtime(), False
    _cancel_timer_locked()


def _cancel_timer_locked() -> None:
    global _timer
    if _timer is not None:
        _timer.cancel()
        _timer = None


def _flush_locked() -> None:
    if _dirty and _cache is not None and _cache_path == str(STORE_FILE):
        try:
            _save_locked(_cache)
        except OSError:
            pass                             # the next record schedules another write


def _save_soon_locked() -> None:
    """The cache changed: write it within SAVE_DELAY s (one write for all the checks of that time)."""
    global _dirty, _timer
    _dirty = True
    if _timer is None:
        _timer = threading.Timer(SAVE_DELAY, _on_timer)
        _timer.daemon = True
        _timer.start()


def _on_timer() -> None:
    global _timer
    with _lock:
        _timer = None
        _flush_locked()


def flush() -> None:
    """Write pending records now (exit, backup)."""
    with _lock:
        _cancel_timer_locked()
        _flush_locked()


atexit.register(flush)


def reload() -> None:
    """Forget the cached store (after a restore from a backup)."""
    global _cache, _dirty
    with _lock:
        _cancel_timer_locked()
        if _dirty and _file_mtime() == _disk_mtime:
            _flush_locked()                  # the file is still ours: pending records are not lost
        _dirty = False
        _cache = None


def _save_locked(data: dict) -> None:
    tmp = Path(str(STORE_FILE) + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        # 18.11.2026 (CPU of the GUI): compact JSON through json.dumps - json.dump(indent=1) always runs the pure
        # Python encoder (~280 ms for the 2 MB file, on every IP check); dumps without indent uses the C encoder
        # (~45 ms, ~1.5 MB). Same data, any json loader (load() here, the .hbak backups) reads it as before.
        f.write(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, STORE_FILE)
    global _disk_mtime, _dirty
    _disk_mtime, _dirty = _file_mtime(), False


def _prune(entry: dict, now: float) -> None:
    horizon = now - RETENTION_DAYS * DAY
    entry["records"] = [r for r in entry.get("records", []) if r.get("to", 0) >= horizon]
    if "bridge_records" in entry:
        entry["bridge_records"] = [r for r in entry["bridge_records"] if r.get("to", 0) >= horizon]
    if "bridge_events" in entry:
        entry["bridge_events"] = [ev for ev in entry["bridge_events"] if ev.get("at", 0) >= horizon]


def _entry_locked(port: int, name: str = "") -> dict:
    """The proxy's live entry in the cache (created when missing); the caller holds _lock."""
    global _cache, _cache_path
    if _cache is None or _cache_path != str(STORE_FILE):
        _cache_path = str(STORE_FILE)
        try:
            with open(STORE_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            _cache = raw if isinstance(raw, dict) and isinstance(raw.get("proxies"), dict) else empty()
        except (OSError, ValueError):
            _cache = empty()
        _note_read_locked()
    entry = _cache["proxies"].setdefault(str(port), {"records": []})
    if name:
        entry["name"] = name
    return entry


def record(port: int, ok: bool, ip: str = "", country: str = "", flag: str = "", error: str = "",
           name: str = "", now: Optional[float] = None) -> dict:
    """Add one IP check of the proxy on `port`; returns its updated entry (a copy)."""
    now = time.time() if now is None else now
    ip = (ip or "").strip()
    ok = bool(ok and ip)
    with _lock:
        entry = _entry_locked(port, name)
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
        _save_soon_locked()
        return _clone(entry)


def entry(port: int) -> dict:
    """The proxy's entry (a copy of that entry only - the Overview asks for every card), {} if never checked."""
    if _cache is None or _cache_path != str(STORE_FILE):
        load()
    with _lock:
        e = (_cache or empty())["proxies"].get(str(port))
        return _clone(e) if e else {}


def last(port: int) -> dict:
    """The scalar fields of the proxy's entry (last_ip, last_country, last_flag, last_ok_at, ip_since, name), {}
    if never checked. 18.11.2026 (CPU of the GUI): ip_view asked entry() per card per poll and so copied all the
    records of the entry (up to ~160 KB) to read 5 values (~16% of the GUI process in py-spy); the values are the
    same as entry(port).get(...), the records are just not copied."""
    if _cache is None or _cache_path != str(STORE_FILE):
        load()
    with _lock:
        e = (_cache or empty())["proxies"].get(str(port)) or {}
        return {k: v for k, v in e.items() if not isinstance(v, (dict, list))}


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


# ── bridge IP of On-Bridge proxies (SYSTEM_PROFILE_SPEC.md 15.4) ──
def record_bridge(port: int, ok: bool, bridge_port: int, ip: str = "", country: str = "", flag: str = "",
                  error: str = "", bridge_name: str = "", name: str = "", now: Optional[float] = None) -> dict:
    """One check of the bridge IP of the On-Bridge proxy on `port` (the exit IP of the bridge on
    `bridge_port`); returns the proxy's updated entry (a copy)."""
    now = time.time() if now is None else now
    ip = (ip or "").strip()
    ok = bool(ok and ip)
    bridge_port = int(bridge_port)
    with _lock:
        entry = _entry_locked(port, name)
        if ok:
            last = entry.setdefault("bridge", {})
            last.update(last_ip=ip, last_ok_at=now, port=bridge_port, name=bridge_name or "")
            last["last_country"] = country or ""
            last["last_flag"] = flag or ""
        records = entry.setdefault("bridge_records", [])
        last_rec = records[-1] if records else None
        same = (last_rec is not None and bool(last_rec.get("ok")) == ok
                and int(last_rec.get("port", 0) or 0) == bridge_port
                and (last_rec.get("ip", "") == ip if ok else True))
        if same:
            last_rec["to"] = now
            last_rec["n"] = int(last_rec.get("n", 1)) + 1
            if not ok and error:
                last_rec["error"] = error[:200]
        else:
            rec: dict[str, Any] = {"from": now, "to": now, "n": 1, "ok": ok, "port": bridge_port,
                                   "name": bridge_name or ""}
            if ok:
                rec.update(ip=ip, country=country or "")
            else:
                rec["error"] = (error or "no answer")[:200]
            records.append(rec)
        _prune(entry, now)
        _save_soon_locked()
        return _clone(entry)


def record_bridge_event(port: int, event: str, bridge_port: Optional[int] = None, strict: bool = False,
                        name: str = "", now: Optional[float] = None) -> None:
    """On-Bridge on / off, bridge choice changed ("on", "off", "choice") - into the proxy's history."""
    now = time.time() if now is None else now
    with _lock:
        entry = _entry_locked(port, name)
        ev: dict[str, Any] = {"at": now, "event": event}
        if bridge_port is not None:
            ev["port"] = int(bridge_port)
        if strict:
            ev["strict"] = True
        entry.setdefault("bridge_events", []).append(ev)
        _prune(entry, now)
        _save_soon_locked()


def bridge_last(port: int) -> dict:
    """The last confirmed bridge IP of the proxy: {last_ip, last_ok_at, port, name, ...}, {} if never."""
    # 18.11.2026: copy only the "bridge" dict, not the whole entry with its records (hot path of bridge_view)
    if _cache is None or _cache_path != str(STORE_FILE):
        load()
    with _lock:
        e = (_cache or empty())["proxies"].get(str(port)) or {}
        return _clone(e.get("bridge") or {})


def bridge_history(port: int, now: Optional[float] = None) -> list[dict]:
    """Bridge checks and On-Bridge events of the last RETENTION_DAYS days, newest first; events have
    "event" and "at" (no "ok")."""
    now = time.time() if now is None else now
    horizon = now - RETENTION_DAYS * DAY
    e = entry(port)
    items = [dict(r) for r in e.get("bridge_records", []) if r.get("to", 0) >= horizon]
    items += [dict(ev, **{"from": ev.get("at", 0), "to": ev.get("at", 0)}) for ev in e.get("bridge_events", [])
              if ev.get("at", 0) >= horizon]
    return sorted(items, key=lambda r: r.get("to", 0), reverse=True)
