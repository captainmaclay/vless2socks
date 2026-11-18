"""Sandbox: the Update tab (same op names and reply shapes as host_web/update.py). No GitHub, no download, no exit.

A check "takes" CHECK_S seconds, then resolves by the mock scenario (update.sandbox): "available" (9.9.9, the
default), "up_to_date" or "error". Frozen mode (update.sandbox {frozen: true}) fakes the download progress up to
100 % and the "restarting" phase - nothing is swapped and nothing exits.
"""

from __future__ import annotations

import time

from main_ui.ctx import HostError
from main_ui.sandbox import sb_op

CURRENT = "1.4.2"
CHECK_S = 1.0
DL_S = 2.0
PAGE = "https://github.com/captainmaclay/vless2socks/releases/tag/v9.9.9"
TEXT = {
    "not_checked": "Ещё не проверялось.",
    "checking": "Проверяю GitHub…",
    "up_to_date": "У вас последняя версия.",
    "available": "Вышла версия {v}.",
    "error": "Проверка не удалась: {e}",
    "downloading": "Скачиваю новую версию… {p}%",
    "failed": "Обновить не удалось: {e}",
    "restarting": "Скачано. Перезапускаю в новой версии…",
}
ERROR = "GitHub недоступен: direct: URLError: timed out [mock]"


def seed() -> dict:
    return {"scenario": "available", "frozen": False, "result": None, "check_until": None, "dl_start": None,
            "phase_own": ""}


def _st(state):
    return state.setdefault("update", seed())


def _advance(u) -> None:
    now = time.time()
    if u["check_until"] is not None and now >= u["check_until"]:
        u["check_until"] = None
        sc = u["scenario"]
        if sc == "error":
            u["result"] = {"latest": None, "available": False, "error": ERROR, "checked_at": now}
        elif sc == "up_to_date":
            u["result"] = {"latest": {"version": CURRENT, "tag": f"v{CURRENT}", "page_url": PAGE.replace("9.9.9", CURRENT),
                                      "notes": ""}, "available": False, "error": "", "checked_at": now}
        else:
            u["result"] = {"latest": {"version": "9.9.9", "tag": "v9.9.9", "page_url": PAGE,
                                      "notes": "Демо-релиз песочницы.\nSHA-256 exe: " + "0" * 64},
                           "available": True, "error": "", "checked_at": now}
    if u["dl_start"] is not None and now - u["dl_start"] >= DL_S:
        u["phase_own"] = "restarting"


def _pct(u) -> int:
    if u["dl_start"] is None:
        return 0
    p = int(min(1.0, (time.time() - u["dl_start"]) / DL_S) * 100)
    return p - p % 5


def _state(state) -> dict:
    u = _st(state)
    _advance(u)
    r = u["result"]
    downloading = u["dl_start"] is not None
    if downloading:
        phase = "restarting" if u["phase_own"] == "restarting" else "downloading"
    elif u["check_until"] is not None:
        phase = "checking"
    elif r is None:
        phase = "not_checked"
    elif r["error"]:
        phase = "error"
    elif r["available"]:
        phase = "available"
    else:
        phase = "up_to_date"
    pct = _pct(u)
    ver = r["latest"]["version"] if r and r["latest"] else ""
    text = TEXT[phase].format(v=ver, e=(r or {}).get("error", ""), p=pct)
    return {"current": CURRENT, "latest": dict(r["latest"]) if r and r["latest"] else None,
            "available": bool(r and r["available"]), "checked_at": r["checked_at"] if r else None,
            "checking": u["check_until"] is not None, "downloading": downloading, "pct": pct if downloading else 0,
            "phase": phase, "status_text": text, "error": (r or {}).get("error", "") or "", "frozen": u["frozen"]}


@sb_op("update.state")
def update_state(state, args):
    return _state(state)


@sb_op("update.check")
def update_check(state, args):
    u = _st(state)
    _advance(u)
    if u["check_until"] is not None or u["dl_start"] is not None:
        return {"started": False, **_state(state)}
    u["check_until"] = time.time() + CHECK_S
    return {"started": True, **_state(state)}


@sb_op("update.start")
def update_start(state, args):
    if args.get("confirm") is not True:
        raise HostError("нужно подтверждение", "bad_args")
    u = _st(state)
    _advance(u)
    r = u["result"]
    if not r or not r["available"]:
        raise HostError("обновления нет: сначала проверьте", "no_update")
    if u["dl_start"] is not None:
        raise HostError("обновление уже скачивается", "busy")
    if not u["frozen"]:
        return {"frozen": False, "open_url": r["latest"]["page_url"], "version": r["latest"]["version"]}
    u["dl_start"] = time.time()
    return {"frozen": True, "started": True, "version": r["latest"]["version"], "at": u["dl_start"]}


@sb_op("update.sandbox")
def update_sandbox(state, args):
    """Mock controls: {scenario?, frozen?, reset?}."""
    u = _st(state)
    if args.get("reset"):
        u.update(seed())
    if "scenario" in args:
        if args["scenario"] not in ("available", "up_to_date", "error"):
            raise HostError("сценарий: available | up_to_date | error", "bad_args")
        u["scenario"] = args["scenario"]
    if "frozen" in args:
        u["frozen"] = bool(args["frozen"])
    return {"scenario": u["scenario"], **_state(state)}
