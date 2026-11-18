"""host_web: the Update tab (gui.py _build_update_tab / check_updates_now / start_update, updater.py) without dialogs.

update.state reads the host's own update fields (the same ones the Tk tab and the header button show);
update.check is check_updates_now(manual=True); update.start (danger) is start_update minus the askyesno: from the
source tree it only returns the release page (the web opens it), the frozen .exe downloads, swaps itself and
EXITS (every proxy stops) - the web confirms first and sends the token.
"""

from __future__ import annotations

import os
import sys
import threading
import time

from host_web import WebError, op

PHASE_TEXT = {
    "not_checked": "Ещё не проверялось.",
    "checking": "Проверяю GitHub…",
    "up_to_date": "У вас последняя версия.",
}


def _updater():
    import updater
    return updater


def _frozen() -> bool:
    try:
        from vless2socks.paths import FROZEN
        return bool(FROZEN)
    except Exception:
        return bool(getattr(sys, "frozen", False))


def _phase(app) -> str:
    res = getattr(app, "_update_result", None)
    own = getattr(app, "_web_update_phase", "")
    if getattr(app, "_update_downloading", False):
        return "restarting" if own == "restarting" else "downloading"
    if own in ("failed", "restarting"):
        return own
    if getattr(app, "_update_checking", False):
        return "checking"
    if res is None:
        return "not_checked"
    if res.error:
        return "error"
    if res.available and res.latest is not None:
        return "available"
    return "up_to_date"


def state(app) -> dict:
    up = _updater()
    res = getattr(app, "_update_result", None)
    latest = getattr(res, "latest", None) if res is not None else None
    phase = _phase(app)
    return {
        "current": up.current_version(),
        "latest": ({"version": latest.version, "tag": latest.tag, "page_url": latest.page_url,
                    "notes": (latest.notes or "")[:4000]} if latest is not None else None),
        "available": bool(res is not None and res.available and not res.error and latest is not None),
        "checked_at": getattr(res, "checked_at", None) if res is not None else None,
        "checking": bool(getattr(app, "_update_checking", False)),
        "downloading": bool(getattr(app, "_update_downloading", False)),
        "pct": int(getattr(app, "_update_pct", 0) or 0) if getattr(app, "_update_downloading", False) else 0,
        "phase": phase,
        "status_text": str(getattr(app, "_update_status", "") or PHASE_TEXT.get(phase, "")),
        "error": (res.error if res is not None and res.error else getattr(app, "_web_update_error", "") or ""),
        "frozen": _frozen(),
    }


@op("update.state", tk=False)
def update_state(app, args: dict) -> dict:
    return state(app)


@op("update.check")
def update_check(app, args: dict) -> dict:
    if getattr(app, "_update_checking", False) or getattr(app, "_update_downloading", False):
        return {"started": False, **state(app)}
    app._web_update_phase = ""
    app._web_update_error = ""
    app.check_updates_now(manual=True)
    return {"started": True, **state(app)}


@op("update.start", danger=True)
def update_start(app, args: dict) -> dict:
    """{confirm: true}. Not frozen -> {frozen: false, open_url}. Frozen -> download + swap + exit of the host."""
    if args.get("confirm") is not True:
        raise WebError("нужно подтверждение", "bad_args")
    latest = app.update_available()
    if latest is None:
        raise WebError("обновления нет: сначала проверьте", "no_update")
    if getattr(app, "_update_downloading", False):
        raise WebError("обновление уже скачивается", "busy")
    if not _frozen():
        return {"frozen": False, "open_url": latest.page_url, "version": latest.version}
    up = _updater()
    from i18n import t
    app._web_update_phase = ""
    app._web_update_error = ""
    app._update_downloading = True
    app._update_pct = 0
    app._update_status = t("upd_downloading", pct=0)
    app._refresh_update_ui()
    proxies = app._subscription_fallback_proxies()
    target = sys.executable
    dest = os.path.join(up.download_dir(), f"vless2socks-{latest.version}.exe")

    def progress(done, total):
        if total:
            pct = int(done * 100 / total)
            if pct != getattr(app, "_update_pct", -1) and pct % 5 == 0:
                app._update_pct = pct
                app.after(0, lambda p=pct: app._set_update_status(t("upd_downloading", pct=p)))

    def failed(err):
        app._update_downloading = False
        app._web_update_phase = "failed"
        app._web_update_error = str(err)
        app._set_update_status(t("upd_failed", err=err))
        app._log(f"⚠️ [Update] {err}")

    def work():
        try:
            up.download(latest, dest, proxies, progress=progress)
            up.launch_swap(dest, target)
        except Exception as err:                    # noqa: BLE001
            app.after(0, lambda e=err: failed(e))
            return
        app._web_update_phase = "restarting"
        app.after(0, app._on_update_ready)            # status "restarting", then _exit in 300 ms
    threading.Thread(target=work, name="update-download-web", daemon=True).start()
    return {"frozen": True, "started": True, "version": latest.version, "at": time.time()}
