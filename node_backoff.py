"""Watcher hold: automatic back-off of nodes that do not come up, and the user's stop-list (18.11.2026).

Problem it solves: the Watcher (proxy_watcher.Reviver, the per-proxy auto-reconnect) and the Auto-Rotation kept
restarting nodes that never come up (dead AmneziaWG / VLESS servers) - forever, every couple of minutes.

* Back-off (automatic). Every start of a node is counted (ProxyInstance start success / launch error ->
  ``note_start``). A node that was started FAIL_LIMIT times in a row without a stable run (running and healthy for
  STABLE_S) and is down / unhealthy again goes on a *pause*: 10 min, then 30 min, 2 h, 6 h (PAUSE_STEPS_S, the last
  one repeats). While paused, the Watcher does not start or revive it (proxy_watcher.is_watched -> False), the
  per-proxy auto-reconnect and the self-recovery restart skip it, and the Auto-Rotation does not pick it
  (auto_rotation.snapshot). After the pause the Watcher has FAIL_LIMIT more tries, then the next, longer pause.
  A stable run (whoever started it) or a manual start by the user (``manual_start``) clears the pause and the level.
  Never paused automatically: SystemProxy / WorkProxy - they carry the system traffic; a Bridge / TelegramProxy only
  while it is the last one of its flag still tried (19.11.2026, see _exempt); and nothing is paused while no node at
  all runs healthy (the network is down: every node fails the same way).
* Stop-list (manual). Nodes the Watcher and the Auto-Rotation never touch at all: not started, not revived, not
  restarted, not picked, not stopped by the rotation. A manual start by the user still works (the node stays on the
  list). Chains (the chains mod, IPC NODE_START) are not governed by it.

State: runtime/watcher_backoff.json next to settings.json (never settings.json itself) - loaded once, saved on every
change (atomic replace). Events (start / exit / pause / pause over / reset / stop-list) go to logs/watcher.log
(rotated at LOG_MAX_BYTES) and to the GUI log (set_logger).

File format (version 1)::

    {"version": 1,
     "stoplist": {"Proxy-272": {"name": "CA-FREE#20", "port": 1320, "at": 1763430000.0, "note": "..."}},
     "nodes":    {"Proxy-9":   {"fails": 2, "level": 1, "until": 1763431800.0, "last_start": 1763430100.0,
                                "name": "...", "port": 1089, "reason": "..."}}}

``until`` / ``at`` / ``last_start`` are Unix times (survive a restart of the GUI). No Tk code here.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

import settings_manager

STATE_VERSION = 1
FAIL_LIMIT = 3                               # starts in a row without a stable run -> pause
PAUSE_STEPS_S = (10 * 60, 30 * 60, 2 * 3600, 6 * 3600)
STABLE_S = 120.0                             # running + healthy this long = a successful start
START_GRACE_S = 60.0                         # a fresh start gets this long before it counts as failed
LOG_MAX_BYTES = 1024 * 1024                  # logs/watcher.log: rotated at 1 MB, 2 old files kept
LOG_KEEP = 2

_LOCK = threading.RLock()
_STATE: Optional["HoldState"] = None
_STATE_PATH: Optional[Path] = None
_logger: Optional[Callable[[str], None]] = None
_up_since: dict[str, float] = {}             # sid -> wall time since it runs healthy (memory only)


# ── paths / logging ──
def state_path() -> Path:
    return Path(settings_manager.SETTINGS_FILE).parent / "runtime" / "watcher_backoff.json"


def log_path() -> Path:
    return Path(settings_manager.SETTINGS_FILE).parent / "logs" / "watcher.log"


def set_logger(fn: Optional[Callable[[str], None]]) -> None:
    """The GUI log (VlessApp._log); the file log is written anyway."""
    global _logger
    _logger = fn


def log(msg: str, gui: bool = True) -> None:
    """One line to logs/watcher.log (best effort) and, when `gui`, to the GUI log."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            try:
                if path.stat().st_size > LOG_MAX_BYTES:
                    for i in range(LOG_KEEP, 0, -1):
                        src = path.with_name(f"{path.name}.{i - 1}") if i > 1 else path
                        if src.exists():
                            os.replace(src, path.with_name(f"{path.name}.{i}"))
            except OSError:
                pass
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except OSError:
        pass
    if gui and _logger is not None:
        try:
            _logger(f"👁 [Watcher] {msg}")
        except Exception:
            pass


# ── identity ──
def sid_of(inst_or_sid: Any) -> str:
    if isinstance(inst_or_sid, str):
        return inst_or_sid.strip()
    cfg = getattr(inst_or_sid, "cfg", None) or {}
    return str(cfg.get("sid") or "").strip()


def _label(inst: Any) -> tuple[str, int]:
    try:
        name = inst.get_display_name()
    except Exception:
        name = str((getattr(inst, "cfg", None) or {}).get("name") or "")
    try:
        port = int(inst.get_listen()[1])
    except Exception:
        try:
            port = int(str((getattr(inst, "cfg", None) or {}).get("listen", "")).rpartition(":")[2])
        except ValueError:
            port = 0
    return name, port


def _who(sid: str, name: str = "", port: int = 0) -> str:
    return f"{name or sid} ({sid}{' :' + str(port) if port else ''})"


def hhmm(ts: float) -> str:
    """"HH:MM" of a Unix time; with the date when it is not today."""
    lt = time.localtime(ts)
    if time.strftime("%Y%m%d", lt) != time.strftime("%Y%m%d"):
        return time.strftime("%d.%m %H:%M", lt)
    return time.strftime("%H:%M", lt)


def _dur(s: float) -> str:
    s = int(round(s))
    if s >= 3600 and s % 3600 == 0:
        return f"{s // 3600} h"
    if s >= 3600:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return f"{max(1, s // 60)} min"


# ── state ──
class HoldState:
    def __init__(self, data: Optional[dict] = None):
        data = data if isinstance(data, dict) else {}
        self.stoplist: dict[str, dict] = {}
        for sid, v in (data.get("stoplist") or {}).items():
            if sid:
                v = v if isinstance(v, dict) else {}
                self.stoplist[str(sid)] = {"name": str(v.get("name") or ""), "port": _int(v.get("port")),
                                           "at": _float(v.get("at")), "note": str(v.get("note") or "")}
        self.nodes: dict[str, dict] = {}
        for sid, v in (data.get("nodes") or {}).items():
            if sid and isinstance(v, dict):
                self.nodes[str(sid)] = {"fails": _int(v.get("fails")), "level": _int(v.get("level")),
                                        "until": _float(v.get("until")), "last_start": _float(v.get("last_start")),
                                        "name": str(v.get("name") or ""), "port": _int(v.get("port")),
                                        "reason": str(v.get("reason") or "")}

    def to_dict(self) -> dict:
        # the plain try counters live in memory: only nodes with a pause / a level are written
        return {"version": STATE_VERSION, "stoplist": dict(sorted(self.stoplist.items())),
                "nodes": {s: e for s, e in sorted(self.nodes.items()) if e["level"] or e["until"]}}

    @classmethod
    def load(cls, path: Path) -> "HoldState":
        try:
            with open(path, "r", encoding="utf-8") as f:
                return cls(json.load(f))
        except (OSError, ValueError):
            return cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _float(v) -> float:
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0


def state() -> HoldState:
    """The process-wide state (loaded once per state file: tests switch settings folders)."""
    global _STATE, _STATE_PATH
    with _LOCK:
        path = state_path()
        if _STATE is None or _STATE_PATH != path:
            _STATE, _STATE_PATH = HoldState.load(path), path
            _up_since.clear()
        return _STATE


def save() -> None:
    with _LOCK:
        if _STATE is not None and _STATE_PATH is not None:
            try:
                _STATE.save(_STATE_PATH)
            except OSError:
                pass


def reset_cache() -> None:
    global _STATE, _STATE_PATH
    with _LOCK:
        _STATE, _STATE_PATH = None, None
        _up_since.clear()


# ── queries ──
def is_stoplisted(x: Any) -> bool:
    sid = sid_of(x)
    return bool(sid) and sid in state().stoplist


def paused_until(x: Any, now: Optional[float] = None) -> float:
    """Unix time the pause ends, 0 when the node is not paused."""
    sid = sid_of(x)
    if not sid:
        return 0.0
    e = state().nodes.get(sid)
    until = float(e["until"]) if e else 0.0
    return until if until > (time.time() if now is None else now) else 0.0


def is_paused(x: Any, now: Optional[float] = None) -> bool:
    return paused_until(x, now) > 0


def blocked(x: Any, now: Optional[float] = None) -> bool:
    """May the Watcher / the Auto-Rotation NOT touch this node now? (stop-list or a running pause)"""
    try:
        return is_stoplisted(x) or is_paused(x, now)
    except Exception:
        return False


def view(x: Any, now: Optional[float] = None) -> dict:
    """What the web UI shows: hold "stop" / "pause" / "", the pause end (Unix time + "HH:MM"), level and fails."""
    sid = sid_of(x)
    st = state()
    e = st.nodes.get(sid) or {}
    until = paused_until(sid, now)
    hold = "stop" if sid in st.stoplist else ("pause" if until else "")
    return {"hold": hold, "until": until, "until_text": hhmm(until) if until else "",
            "level": int(e.get("level") or 0), "fails": int(e.get("fails") or 0), "reason": str(e.get("reason") or ""),
            "stop_note": str((st.stoplist.get(sid) or {}).get("note") or "")}


def snapshot() -> dict:
    """All holds (for the API / a list): {"stoplist": [...], "paused": [...]}."""
    now = time.time()
    st = state()
    with _LOCK:
        stop = [{"sid": s, **v} for s, v in sorted(st.stoplist.items())]
        paused = [{"sid": s, "until": e["until"], "until_text": hhmm(e["until"]), "level": e["level"],
                   "name": e["name"], "port": e["port"], "reason": e["reason"]}
                  for s, e in sorted(st.nodes.items()) if e["until"] > now]
    return {"stoplist": stop, "paused": paused, "fail_limit": FAIL_LIMIT,
            "pause_steps_s": list(PAUSE_STEPS_S)}


# ── events ──
def _entry(st: HoldState, sid: str, inst: Any = None) -> dict:
    e = st.nodes.get(sid)
    if e is None:
        e = st.nodes[sid] = {"fails": 0, "level": 0, "until": 0.0, "last_start": 0.0, "name": "", "port": 0,
                             "reason": ""}
    if inst is not None:
        e["name"], e["port"] = _label(inst)
    return e


def note_start(inst: Any, ok: bool = True, by: str = "", now: Optional[float] = None) -> None:
    """A start of the node is over (launcher up, or a launch error): one more try without a stable run yet."""
    sid = sid_of(inst)
    if not sid:
        return
    now = time.time() if now is None else now
    with _LOCK:
        st = state()
        e = _entry(st, sid, inst)
        e["fails"] += 1
        e["last_start"] = now
        _up_since.pop(sid, None)
        if e["level"] or e["until"]:
            save()
    name, port = e["name"], e["port"]
    if ok:
        log(f"start: {_who(sid, name, port)}{' by ' + by if by else ''} (try {e['fails']} without a stable run)",
            gui=False)
    else:
        log(f"start failed: {_who(sid, name, port)}{' by ' + by if by else ''} (try {e['fails']})", gui=False)


def note_exit(inst: Any, code: Any = None, now: Optional[float] = None) -> None:
    """The node's process ended on its own (not a user's stop)."""
    sid = sid_of(inst)
    if not sid:
        return
    now = time.time() if now is None else now
    e = state().nodes.get(sid) or {}
    name, port = _label(inst)
    ran = f" after {int(now - e['last_start'])} s" if e.get("last_start") else ""
    _up_since.pop(sid, None)
    log(f"exit: {_who(sid, name, port)} - process ended (code {code}){ran}", gui=False)


def manual_start(inst: Any) -> bool:
    """The user starts the node by hand: the pause and the failure count are cleared (the stop-list stays).
    True when there was something to clear."""
    sid = sid_of(inst)
    if not sid:
        return False
    with _LOCK:
        st = state()
        e = st.nodes.pop(sid, None)
        if e is None:
            return False
        save()
    if e.get("until", 0) > time.time() or e.get("level"):
        name, port = _label(inst)
        log(f"pause cleared: {_who(sid, name, port)} - started by the user")
        return True
    return False


def unpause(sid: str, name: str = "", port: int = 0, by: str = "the user") -> bool:
    with _LOCK:
        st = state()
        e = st.nodes.pop(sid, None)
        if e is None:
            return False
        save()
    log(f"pause cleared: {_who(sid, name or e.get('name', ''), port or e.get('port', 0))} - by {by}")
    return True


def pause(inst_or_sid: Any, seconds: float, reason: str = "by the user", name: str = "", port: int = 0) -> float:
    """Pause a node for `seconds` by hand (level unchanged). Returns the end time."""
    sid = sid_of(inst_or_sid)
    if not sid:
        return 0.0
    until = time.time() + max(60.0, float(seconds))
    with _LOCK:
        st = state()
        e = _entry(st, sid, None if isinstance(inst_or_sid, str) else inst_or_sid)
        if name:
            e["name"] = name
        if port:
            e["port"] = port
        e["until"], e["fails"], e["reason"] = until, 0, reason
        save()
    log(f"pause: {_who(sid, e['name'], e['port'])} until {hhmm(until)} ({reason})")
    return until


def set_stoplisted(sid: str, on: bool, name: str = "", port: int = 0, note: str = "") -> bool:
    """Put a node on / off the stop-list. True when something changed."""
    sid = sid_of(sid)
    if not sid:
        return False
    with _LOCK:
        st = state()
        if on:
            if sid in st.stoplist:
                return False
            st.stoplist[sid] = {"name": name, "port": int(port or 0), "at": time.time(), "note": note}
        else:
            if sid not in st.stoplist:
                return False
            old = st.stoplist.pop(sid)
            name, port = name or old.get("name", ""), port or old.get("port", 0)
            st.nodes.pop(sid, None)                     # off the list: a clean start, no old pause
        save()
    log(f"stop-list {'+' if on else '-'}: {_who(sid, name, port)}"
        + (" - the Watcher and the Auto-Rotation leave it alone" if on else " - watched as usual again"))
    return True


def _exempt(inst: Any, insts: Sequence[Any] = (), st: Optional[HoldState] = None, now: Optional[float] = None) -> bool:
    """Never paused automatically by `sweep`.

    * SystemProxy / WorkProxy: always (the system / work traffic rides them).
    * Bridge / TelegramProxy (19.11.2026): only the last one of its flag still tried - no other node of that flag is
      left that is neither on the stop-list nor paused. Before, every bridge / Telegram node was exempt and 9 dead
      bridges were restarted in a loop forever ("try 29 without a stable run"); now the dead ones pause like any node
      (a paused bridge is out of the chains' bridge pool too), a live one of the flag keeps them pausing, and at least
      one bridge / Telegram node is always tried. When its pause ends, a returning node takes the "last" role over.
    """
    try:
        import proxy_watcher
        if not proxy_watcher.always_watched(inst):
            return False
        if bool(inst.is_system_proxy()) or proxy_watcher._is_work(inst):
            return True
        st = state() if st is None else st
        now = time.time() if now is None else now
        for is_flag in (proxy_watcher._is_bridge, proxy_watcher._is_telegram):
            if is_flag(inst) and not _others_of_flag_tried(inst, insts, is_flag, st, now):
                return True
        return False
    except Exception:
        return False


def _others_of_flag_tried(inst: Any, insts: Sequence[Any], is_flag: Callable[[Any], bool], st: HoldState,
                          now: float) -> bool:
    """Is any other node of the flag still tried (or running healthy): not on the stop-list and not paused?"""
    me = sid_of(inst)
    for x in insts:
        sid = sid_of(x)
        if x is inst or not sid or sid == me or sid in st.stoplist:
            continue
        try:
            if not is_flag(x):
                continue
        except Exception:
            continue
        e = st.nodes.get(sid)
        if e is not None and e["until"] > now:
            continue
        return True
    return False


def sweep(instances: Iterable[Any], now: Optional[float] = None) -> list[str]:
    """After every health sweep (GUI thread): stable runs clear the back-off, nodes with FAIL_LIMIT failed starts that
    are down / unhealthy go on the next pause, ended pauses are logged. Returns the logged event lines."""
    now = time.time() if now is None else now
    insts = list(instances)
    st = state()
    events: list[str] = []
    net_ok = any(getattr(i, "running", False) and getattr(i, "healthy", False) for i in insts)
    dirty = False
    with _LOCK:
        for inst in insts:
            sid = sid_of(inst)
            if not sid:
                continue
            running = bool(getattr(inst, "running", False))
            healthy = running and bool(getattr(inst, "healthy", False))
            if healthy:
                _up_since.setdefault(sid, now)
            else:
                _up_since.pop(sid, None)
            e = st.nodes.get(sid)
            if e is None:
                continue
            if healthy and now - _up_since[sid] >= STABLE_S:
                st.nodes.pop(sid, None)
                dirty = True
                if e["level"] or e["until"] > now:
                    events.append(f"stable: {_who(sid, e['name'], e['port'])} runs healthy - back-off cleared")
                continue
            if e["until"]:
                if e["until"] > now:
                    continue
                e["until"], e["fails"] = 0.0, 0
                dirty = True
                events.append(f"pause over: {_who(sid, e['name'], e['port'])} - the Watcher may try it again "
                              f"({FAIL_LIMIT} tries)")
                continue
            if (e["fails"] < FAIL_LIMIT or sid in st.stoplist or healthy or getattr(inst, "is_transitioning", False)
                    or now - e["last_start"] < START_GRACE_S or not net_ok or _exempt(inst, insts, st, now)):
                continue
            step = PAUSE_STEPS_S[min(e["level"], len(PAUSE_STEPS_S) - 1)]
            e["until"] = now + step
            e["reason"] = f"{e['fails']} starts without a stable run"
            e["level"] += 1
            e["fails"] = 0
            e["name"], e["port"] = _label(inst)
            dirty = True
            events.append(f"pause: {_who(sid, e['name'], e['port'])} until {hhmm(e['until'])} ({_dur(step)}, "
                          f"level {e['level']}) - {e['reason']}, {'running unhealthy' if running else 'down'}")
        if dirty:
            save()
    for ev in events:
        log(ev)
    return events
