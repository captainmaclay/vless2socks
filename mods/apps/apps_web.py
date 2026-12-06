"""Mod "apps": the control-port command `WEB <json>` for the web view of the main window (webui_proto, #/mods/apps).

The web view edits settings.json "apps" / "chains" itself (like the web view of the chains mod) and asks the mod only
for what lives in this process: the Watcher / TUN state, the scheduler task, the log, the traffic report, the update.
One line in, one JSON line out: {"ok": true, ...} | {"ok": false, "error": "...", "code": "..."}.

    WEB {"op": "state"}                       -> {watcher, snapshot, task, code_stale, code_stamp, status:[...], log_n}
    WEB {"op": "log", "args": {"after": n}}   -> {lines:[{seq, ts, text}]}   (mod LOG + status lines, numbered)
    WEB {"op": "task", "args": {"do": "install"|"remove"}}  -> {started: bool}  (UAC once; the result - status/log)
    WEB {"op": "traffic", "args": {"sys": s}} -> {title, ports, tcp, udp, other, recent, text}
    WEB {"op": "update"}                      -> {started: bool|null}  ("Обновить сейчас": the mod restarts itself)

attach(console, log) hooks console.status once (the web sees the status lines too). Tk work goes through console._ui;
nothing here waits for the Tk thread except "update" (posted, not awaited).
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Optional

MAX_LINES = 400
_lock = threading.Lock()


class _Feed:
    """Numbered lines: the mod LOG (strings "HH:MM:SS text") and the status lines of the window."""

    def __init__(self) -> None:
        self.seq = 0
        self.lines: list[dict] = []
        self.status: list[dict] = []
        self.seen_log = 0                       # how many LOG entries were taken (LOG keeps its last 200)
        self.last_log: Optional[str] = None

    def add(self, text: str, ts: str = "", kind: str = "log") -> dict:
        self.seq += 1
        item = {"seq": self.seq, "ts": ts or time.strftime("%H:%M:%S"), "text": text, "kind": kind}
        self.lines.append(item)
        del self.lines[:-MAX_LINES]
        if kind == "status":
            self.status.append(item)
            del self.status[:-20]
        return item

    def pull(self, log: list) -> None:
        """New entries of the mod's LOG (a list trimmed from the front: find where we stopped by the last text)."""
        if not log:
            return
        start = 0
        if self.last_log is not None:
            try:
                start = len(log) - list(reversed(log)).index(self.last_log)
            except ValueError:
                start = 0
        for raw in log[start:]:
            text = str(raw)
            ts, _, rest = text.partition(" ")
            if len(ts) == 8 and ts.count(":") == 2:
                self.add(rest, ts)
            else:
                self.add(text)
        self.last_log = str(log[-1])


def attach(console: Any) -> _Feed:
    """The feed of `console` (made on first use): console.status also lands in it."""
    with _lock:
        feed = getattr(console, "_web_feed", None)
        if feed is not None:
            return feed
        feed = _Feed()
        console._web_feed = feed
        orig = console.status

        def status(text: str) -> None:
            if text:
                with _lock:
                    feed.add(str(text), kind="status")
            orig(text)
        console.status = status
        return feed


def _err(text: str, code: str = "") -> str:
    return json.dumps({"ok": False, "error": text, "code": code}, ensure_ascii=False)


def _ok(**kw) -> str:
    return json.dumps({"ok": True, **kw}, ensure_ascii=False, default=str)


def reply(console: Any, rest: str, log: Optional[list] = None, stale=None) -> str:
    """One `WEB <json>` line of the control port. `log` - apps_console.LOG; `stale()` - newer code on disk."""
    try:
        req = json.loads(rest or "{}")
    except ValueError:
        return _err("bad json", "bad_args")
    if not isinstance(req, dict):
        return _err("bad json", "bad_args")
    op = str(req.get("op") or "")
    args = req.get("args") if isinstance(req.get("args"), dict) else {}
    feed = attach(console)
    with _lock:
        feed.pull(list(log or []))
    try:
        if op == "state":
            return _ok(**state(console, feed, stale))
        if op == "log":
            after = int(args.get("after") or 0)
            with _lock:
                lines = [x for x in feed.lines if x["seq"] > after]
            return _ok(lines=lines)
        if op == "task":
            return _ok(**task(console, str(args.get("do") or "")))
        if op == "traffic":
            return _ok(**traffic(console, str(args.get("sys") or "")))
        if op == "update":
            return _ok(**update(console))
    except ValueError as e:
        return _err(str(e), "bad_args")
    except KeyError as e:
        return _err(f"не найдено: {e}", "not_found")
    return _err(f"неизвестная операция {op}", "unknown_op")


def state(console: Any, feed: _Feed, stale=None) -> dict:
    snap = console.watcher.snapshot() if hasattr(console.watcher, "snapshot") else {}
    snap = {k: v for k, v in snap.items() if k != "nodes"}          # the node list is the host's, not needed here
    data = getattr(console, "data", {}) or {}
    try:
        is_stale = bool(stale()) if stale else False
    except Exception:
        is_stale = False
    with _lock:
        status = list(feed.status[-5:])
        last = feed.seq
    return {"watcher": bool(data.get("watcher")), "snapshot": snap, "task": str(getattr(console, "task", "unknown")),
            "host": snap.get("host") if snap.get("host") is not None else getattr(console, "nodes", None) is not None,
            "code_stale": is_stale, "status": status, "log_seq": last}


def task(console: Any, do: str) -> dict:
    """Install / remove the scheduler task as the buttons of the window do (UAC once; the Watcher pauses)."""
    if do not in ("install", "remove"):
        raise ValueError("do: install | remove")
    if getattr(console, "task", "") == "busy":
        return {"started": False, "busy": True}
    if do == "install":
        console._ui(lambda: console.install_task())
    else:
        console._ui(lambda: console.remove_task(ask=lambda: True))
    return {"started": True}


def traffic(console: Any, sys_name: str) -> dict:
    """The report of the 🔍 button: what the TUN sent to the proxies of the application (the log of mihomo)."""
    import apps_model
    from apps_texts import t
    _, app = apps_model.find_app(console.data, sys_name)
    if app is None:
        raise KeyError(sys_name)
    ports_of = apps_model.node_ports(console.nodes or [])
    chain_port = apps_model.chain_ports(getattr(console, "chains", None))
    ports: list[int] = []
    for sub in app["subs"]:
        known = chain_port if sub["proto"] == apps_model.CHAIN else ports_of
        for sid in sub["proxies"]:
            if sid in known and known[sid] not in ports:
                ports.append(known[sid])
    title = t("traffic_title", name=app["name"])
    if not ports:
        return {"title": title, "ports": [], "text": t("traffic_none"), "tcp": 0, "udp": 0, "other": 0, "recent": []}
    snap = console.watcher.snapshot() if hasattr(console.watcher, "snapshot") else {}
    tun = console.watcher.tun
    if snap.get("delegated"):
        try:
            from vless2socks import system_tun
            tun = system_tun.manager()
        except Exception:
            tun = None
    if tun is None:
        return {"title": title, "ports": ports, "text": t("traffic_empty"), "tcp": 0, "udp": 0, "other": 0,
                "recent": []}
    rep = tun.traffic_report(ports[0], name=f"app-{sys_name}" if len(ports) > 1 else "")
    text = t("traffic_text", tcp=rep.tcp, udp=rep.udp, other=rep.other,
             recent="\n".join(rep.recent) or t("traffic_empty"))
    return {"title": title, "ports": ports, "text": text, "tcp": rep.tcp, "udp": rep.udp, "other": rep.other,
            "recent": list(rep.recent)}


def update(console: Any) -> dict:
    """"Обновить сейчас" (the web asked the question already): the helper restarts the mod, the TUN comes up again."""
    console._ui(lambda: console.update_now(ask=lambda: True))
    return {"started": True}
