"""host_web: the WSL isolation tab (gui.py _build_wsl_isolation_tab, wsl-proxy-isolation/) as background jobs.

Runs in the HOST (like the Tk tab): one place does WSL work, the backend only relays. Nothing touches WSL until
the user acts: `wsl.status` without refresh only probes the local TCP port; refresh / apply / audit / remove each
start ONE background job (one at a time, "busy" otherwise). Jobs write a log of their own (ring buffer, seq
numbers) that the backend polls with `wsl.log {since}` and turns into SSE `wsl_log` / `wsl_done`; the lines are
mirrored into the Tk tab's journal when it is built. Texts are the Tk ones (Russian, hard-coded there too).
"""

from __future__ import annotations

import collections
import os
import sys
import threading
import time
from typing import Any, Callable, Optional

from host_web import WebError, op

DEFAULT_PORT = 1015
_LOCK = threading.RLock()
_LINES: collections.deque = collections.deque(maxlen=1000)
_JOBS: collections.OrderedDict = collections.OrderedDict()
_ST: dict[str, Any] = {"seq": 0, "job_seq": 0, "busy": None, "status": None, "epoch": ""}


def _empty_status() -> dict:
    return {"module": None, "installed": None, "distro": "", "kernel_isolation": None, "port": None,
            "dns_protected": None, "direct_leak": None, "verdict": "", "checked_at": None}


def modules():
    """(wsl_detector, firewall_isolate, isolation_tester) or None - tests patch this."""
    try:
        from vless2socks.paths import APP_DIR
        d = str(APP_DIR / "wsl-proxy-isolation")
        if d not in sys.path:
            sys.path.insert(0, d)
        import firewall_isolate
        import isolation_tester
        import wsl_detector
        return wsl_detector, firewall_isolate, isolation_tester
    except Exception:
        return None


def check_port(port: int) -> tuple[bool, int]:
    """TCP probe of 127.0.0.1:port (0.3 s), as the Tk tab; no WSL."""
    import socket
    t0 = time.time()
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.3):
            return True, int((time.time() - t0) * 1000)
    except OSError:
        return False, int((time.time() - t0) * 1000)


def reset() -> None:
    """Tests: forget the log, jobs and status."""
    with _LOCK:
        _LINES.clear()
        _JOBS.clear()
        _ST.update({"seq": 0, "job_seq": 0, "busy": None, "status": None, "epoch": ""})


def _status() -> dict:
    with _LOCK:
        if _ST["status"] is None:
            _ST["status"] = _empty_status()
        return _ST["status"]


def _log(app, job: str, level: str, msg: str) -> None:
    with _LOCK:
        _ST["seq"] += 1
        _LINES.append({"seq": _ST["seq"], "ts": time.strftime("%H:%M:%S"), "job": job, "level": level, "msg": msg})
    fn = getattr(app, "_wsl_log", None)              # the Tk journal, when the tab is built
    if fn is not None:
        try:
            fn(level, msg)
        except Exception:
            pass


def _port(args: dict) -> int:
    raw = args.get("port", DEFAULT_PORT)
    try:
        port = int(str(raw).strip())
    except (TypeError, ValueError):
        raise WebError("Некорректный номер порта.", "bad_args")
    if not 1 <= port <= 65535:
        raise WebError("Некорректный номер порта.", "bad_args")
    return port


def _public_job(j: dict) -> dict:
    return {k: j[k] for k in ("id", "action", "state", "ok", "result", "started", "finished", "port")}


def _refresh(app, job: str, port: int) -> None:
    """_wsl_refresh_status (wakes the WSL distro: only inside a job the user started)."""
    st = _status()
    mods = modules()
    if mods is None:
        with _LOCK:
            st.update(module=False, installed=None, kernel_isolation=None, checked_at=time.time())
        return
    detector, fw, _tester = mods
    with _LOCK:
        st["module"] = True
    installed = bool(detector.is_wsl_installed())
    if not installed:
        with _LOCK:
            st.update(installed=False, distro="", kernel_isolation=None, checked_at=time.time())
        return
    distro = detector.get_active_distro() or ""
    kernel = bool(fw.check_wsl_isolation_active(distro=distro or None))
    ok, lat = check_port(port)
    with _LOCK:
        st.update(installed=True, distro=distro, kernel_isolation=kernel,
                  port={"port": port, "ok": ok, "latency_ms": lat}, checked_at=time.time())


def _start(app, action: str, port: Optional[int], work: Callable[[str], Any]) -> dict:
    with _LOCK:
        if _ST["busy"]:
            busy = _JOBS.get(_ST["busy"], {})
            raise WebError(f"уже выполняется: {busy.get('action', '?')}", "busy")
        _ST["job_seq"] += 1
        jid = f"w{_ST['job_seq']}"
        job = {"id": jid, "action": action, "state": "running", "ok": None, "result": None,
               "started": time.time(), "finished": None, "port": port}
        _JOBS[jid] = job
        while len(_JOBS) > 30:
            _JOBS.popitem(last=False)
        _ST["busy"] = jid

    def run():
        ok, result = False, None
        try:
            ok, result = work(jid)
        except Exception as e:                      # noqa: BLE001 - a job reports, never kills the host
            _log(app, jid, "ERROR", f"Ошибка: {e}")
            ok = False
        finally:
            with _LOCK:
                job.update(state="done", ok=bool(ok), result=result, finished=time.time())
                _ST["busy"] = None
    threading.Thread(target=run, name=f"web-wsl-{action}", daemon=True).start()
    return {"job": jid, "action": action}


def _no_module(app, jid: str) -> bool:
    if modules() is None:
        _log(app, jid, "ERROR", "Модуль wsl-proxy-isolation недоступен.")
        with _LOCK:
            _status().update(module=False, checked_at=time.time())
        return True
    return False


@op("wsl.status", tk=False)
def wsl_status(app, args: dict) -> dict:
    """{port?, refresh?} -> the last known status (+ a fresh local port probe). refresh starts a "status" job."""
    port = _port(args) if args.get("port") not in (None, "") else None
    job = None
    if args.get("refresh"):
        p = port or DEFAULT_PORT

        def work(jid):
            if _no_module(app, jid):
                return False, None
            _refresh(app, jid, p)
            return True, None
        try:
            job = _start(app, "status", p, work)["job"]
        except WebError:
            job = None                               # a job is running: it refreshes at its end anyway
    st = dict(_status())
    if port is not None and not args.get("refresh"):
        ok, lat = check_port(port)
        st["port"] = {"port": port, "ok": ok, "latency_ms": lat}
    with _LOCK:
        busy = _ST["busy"]
        st["busy"] = _public_job(_JOBS[busy]) if busy in _JOBS else None
    st["job"] = job
    return st


@op("wsl.active_port")
def wsl_active_port(app, args: dict) -> dict:
    """_wsl_pick_active_port by the node list (gui.py reads inst.port, which ProxyInstance lacks - req 9.6)."""
    for inst in list(getattr(app, "instances", [])):
        if inst.running:
            try:
                port = int(inst.get_listen()[1])
            except (TypeError, ValueError):
                continue
            return {"port": port, "sid": inst.cfg.get("sid", ""), "name": inst.get_display_name(), "found": True}
    return {"port": DEFAULT_PORT, "sid": "", "name": "", "found": False}


@op("wsl.apply", tk=False)
def wsl_apply(app, args: dict) -> dict:
    port = _port(args)

    def work(jid):
        _log(app, jid, "STEP", f"=== Применение изоляции WSL2 на порт {port} ===")
        if _no_module(app, jid):
            return False, None
        _detector, fw, _tester = modules()
        ok = bool(fw.apply_wsl_isolation(port=port))
        if ok:
            _log(app, jid, "SUCCESS", f"✓ Сетевая тюрьма успешно активирована на порт {port}!")
            _log(app, jid, "SUCCESS", f"✓ Переменные окружения socks5h://127.0.0.1:{port} настроены.")
        else:
            _log(app, jid, "ERROR", "✕ Ошибка применения правил изоляции ядра Linux.")
        _refresh(app, jid, port)
        return ok, {"message": "Правила сетевой изоляции WSL2 успешно применены!" if ok
                    else "Ошибка применения правил изоляции."}
    return _start(app, "apply", port, work)


@op("wsl.audit", tk=False)
def wsl_audit(app, args: dict) -> dict:
    port = _port(args)

    def work(jid):
        if _no_module(app, jid):
            return False, None
        _detector, _fw, tester = modules()
        _log(app, jid, "TIMESTAMP", f"--- Запуск комплексного аудита изоляции (порт {port}) ---")
        res = tester.run_isolation_audit(host="127.0.0.1", port=port,
                                         log_callback=lambda lv, m: _log(app, jid, lv, m))
        out = {"dns_leak_protected": bool(res.get("dns_leak_protected")),
               "direct_leak_detected": bool(res.get("direct_leak_detected")),
               "verdict": str(res.get("status") or "")}
        with _LOCK:
            _status().update(dns_protected=out["dns_leak_protected"], direct_leak=out["direct_leak_detected"],
                             verdict=out["verdict"])
        _refresh(app, jid, port)
        return True, out
    return _start(app, "audit", port, work)


@op("wsl.remove", tk=False)
def wsl_remove(app, args: dict) -> dict:
    """{confirm: true, full_clean?: false, port?}. full_clean also removes /etc/nftables.conf, the boot script and
    its wsl.conf line - without it the isolation comes back after a WSL restart (req 9.7)."""
    if args.get("confirm") is not True:
        raise WebError("нужно подтверждение", "bad_args")
    full = bool(args.get("full_clean"))
    port = _port(args) if args.get("port") not in (None, "") else DEFAULT_PORT

    def work(jid):
        _log(app, jid, "STEP", "=== Снятие изоляции WSL2 (восстановление прямого доступа) ===")
        if full:
            _log(app, jid, "INFO", "Полная очистка: /etc/nftables.conf, скрипт автозагрузки и строка в /etc/wsl.conf.")
        if _no_module(app, jid):
            return False, None
        _detector, fw, _tester = modules()
        ok = bool(fw.remove_wsl_isolation(full_clean=full))
        if ok:
            _log(app, jid, "SUCCESS", "✓ Сетевая изоляция снята. Прямой доступ к интернету в WSL2 восстановлен.")
        else:
            _log(app, jid, "ERROR", "✕ Ошибка при удалении правил.")
        _refresh(app, jid, port)
        return ok, {"full_clean": full}
    return _start(app, "remove", port, work)


@op("wsl.log", tk=False)
def wsl_log(app, args: dict) -> dict:
    """{since?: seq} -> {seq, epoch (changes when the host restarts), lines (seq > since), jobs (recent), busy}."""
    try:
        since = int(args.get("since") or 0)
    except (TypeError, ValueError):
        since = 0
    with _LOCK:
        lines = [dict(x) for x in _LINES if x["seq"] > since]
        jobs = [_public_job(j) for j in _JOBS.values()]
        if not _ST["epoch"]:
            _ST["epoch"] = f"{os.getpid()}-{time.time():.0f}"
        return {"seq": _ST["seq"], "epoch": _ST["epoch"], "lines": lines, "jobs": jobs, "busy": _ST["busy"]}


@op("wsl.clear_log", tk=False)
def wsl_clear_log(app, args: dict) -> dict:
    with _LOCK:
        _LINES.clear()
        return {"seq": _ST["seq"]}
