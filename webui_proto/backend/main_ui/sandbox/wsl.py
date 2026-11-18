"""Sandbox: the WSL isolation tab (same op names and reply shapes as host_web/wsl.py). Never runs wsl.exe.

A job is a script of journal lines with due times (no threads): every op first "advances" the clock - lines whose
time has come go into the log, a job whose last line is due ends and applies its effect (isolation on/off,
DNS / leak marks). Deterministic: distro "Ubuntu-24.04", port open when a running demo node listens on it.
"""

from __future__ import annotations

import time
import uuid

from main_ui.ctx import HostError
from main_ui.sandbox import sb_op

STEP = 0.25                     # s between mock journal lines
DEFAULT_PORT = 1015


def seed() -> dict:
    return {"epoch": uuid.uuid4().hex[:8], "seq": 0, "job_seq": 0, "lines": [], "jobs": [], "busy": None,
            "isolated": False, "dns": None, "leak": None, "verdict": "", "checked_at": None, "checked": False}


def _st(state):
    return state.setdefault("wsl", seed())


def _port_open(state, port: int) -> bool:
    if port == DEFAULT_PORT:
        return True
    return any(n.get("running") and int(n.get("port") or 0) == port for n in state.get("nodes") or [])


def _status(state, port=None) -> dict:
    w = _st(state)
    st = {"module": True if w["checked"] else None, "installed": True if w["checked"] else None,
          "distro": "Ubuntu-24.04" if w["checked"] else "", "kernel_isolation": w["isolated"] if w["checked"] else None,
          "port": None, "dns_protected": w["dns"], "direct_leak": w["leak"], "verdict": w["verdict"],
          "checked_at": w["checked_at"]}
    if port is not None:
        st["port"] = {"port": port, "ok": _port_open(state, port), "latency_ms": 1 if _port_open(state, port) else 0}
    return st


def _advance(state) -> None:
    w = _st(state)
    now = time.time()
    for j in w["jobs"]:
        if j["state"] != "running":
            continue
        while j["_script"] and j["_script"][0][0] <= now:
            _, level, msg = j["_script"].pop(0)
            w["seq"] += 1
            w["lines"].append({"seq": w["seq"], "ts": time.strftime("%H:%M:%S"), "job": j["id"], "level": level,
                               "msg": msg})
        if not j["_script"] and j["_end"] <= now:
            eff = j.pop("_effect")
            eff(w)
            w["checked"], w["checked_at"] = True, now
            j.update(state="done", finished=now)
            w["busy"] = None
    w["lines"] = w["lines"][-1000:]


def _public_job(j: dict) -> dict:
    return {k: j[k] for k in ("id", "action", "state", "ok", "result", "started", "finished", "port")}


def _start(state, action: str, port: int, lines: list, ok: bool, result, effect) -> dict:
    w = _st(state)
    if w["busy"]:
        busy = next((j for j in w["jobs"] if j["id"] == w["busy"]), {})
        raise HostError(f"уже выполняется: {busy.get('action', '?')}", "busy")
    w["job_seq"] += 1
    jid = f"w{w['job_seq']}"
    now = time.time()
    script = [(now + STEP * (i + 1), lv, m) for i, (lv, m) in enumerate(lines)]
    job = {"id": jid, "action": action, "state": "running", "ok": ok, "result": result, "started": now,
           "finished": None, "port": port, "_script": script, "_end": now + STEP * (len(lines) + 1),
           "_effect": effect}
    w["jobs"] = (w["jobs"] + [job])[-30:]
    w["busy"] = jid
    return {"job": jid, "action": action}


def _port(args, default=None):
    raw = args.get("port", default)
    if raw in (None, ""):
        return None
    try:
        p = int(str(raw).strip())
    except (TypeError, ValueError):
        raise HostError("Некорректный номер порта.", "bad_args")
    if not 1 <= p <= 65535:
        raise HostError("Некорректный номер порта.", "bad_args")
    return p


@sb_op("wsl.status")
def wsl_status(state, args):
    _advance(state)
    w = _st(state)
    port = _port(args)
    job = None
    if args.get("refresh") and not w["busy"]:
        job = _start(state, "status", port or DEFAULT_PORT, [], True, None, lambda w: None)["job"]
    st = _status(state, port)
    busy = next((j for j in w["jobs"] if j["id"] == w["busy"]), None)
    st["busy"] = _public_job(busy) if busy else None
    st["job"] = job
    return st


@sb_op("wsl.active_port")
def wsl_active_port(state, args):
    for n in state.get("nodes") or []:
        if n.get("running"):
            return {"port": int(n["port"]), "sid": n["sid"], "name": n["name"], "found": True}
    return {"port": DEFAULT_PORT, "sid": "", "name": "", "found": False}


@sb_op("wsl.apply")
def wsl_apply(state, args):
    _advance(state)
    port = _port(args, DEFAULT_PORT)
    lines = [("STEP", f"=== Применение изоляции WSL2 на порт {port} ==="),
             ("INFO", "nftables: таблица inet herdr_filter (loopback разрешён, остальное reject) [mock]"),
             ("INFO", f"/etc/profile.d/herdr_claude_env.sh: ALL_PROXY=socks5h://127.0.0.1:{port} [mock]"),
             ("SUCCESS", f"✓ Сетевая тюрьма успешно активирована на порт {port}!"),
             ("SUCCESS", f"✓ Переменные окружения socks5h://127.0.0.1:{port} настроены.")]

    def eff(w):
        w["isolated"] = True
    return _start(state, "apply", port, lines, True,
                  {"message": "Правила сетевой изоляции WSL2 успешно применены!"}, eff)


@sb_op("wsl.audit")
def wsl_audit(state, args):
    _advance(state)
    port = _port(args, DEFAULT_PORT)
    iso = _st(state)["isolated"]
    lines = [("TIMESTAMP", f"--- Запуск комплексного аудита изоляции (порт {port}) ---"),
             ("STEP", f"1. Доступность SOCKS5 127.0.0.1:{port} и HTTP 127.0.0.1:{port + 10000}"),
             ("SUCCESS", f"✓ SOCKS5 :{port} открыт (1 ms)"),
             ("STEP", "2. Прямой выход из WSL (curl --noproxy '*' https://ifconfig.me) [mock]")]
    if iso:
        lines += [("SUCCESS", "✓ Прямой выход заблокирован ядром (reject)"),
                  ("SUCCESS", "✓ DNS через socks5h (на стороне прокси)"),
                  ("SUCCESS", "🛡️ СТАТУС: ISOLATED. Весь трафик WSL2 идёт только через прокси.")]
        res = {"dns_leak_protected": True, "direct_leak_detected": False, "verdict": "isolated"}
    else:
        lines += [("ERROR", "✕ Прямой выход доступен: 198.51.100.7"),
                  ("WARN", "⚠ DNS не делегирован прокси"),
                  ("INFO", "🌐 СТАТУС: DIRECT. Изоляция снята, свободный прямой доступ.")]
        res = {"dns_leak_protected": False, "direct_leak_detected": True, "verdict": "direct"}

    def eff(w):
        w["dns"], w["leak"], w["verdict"] = res["dns_leak_protected"], res["direct_leak_detected"], res["verdict"]
    return _start(state, "audit", port, lines, True, res, eff)


@sb_op("wsl.remove")
def wsl_remove(state, args):
    _advance(state)
    if args.get("confirm") is not True:
        raise HostError("нужно подтверждение", "bad_args")
    full = bool(args.get("full_clean"))
    port = _port(args, DEFAULT_PORT)
    lines = [("STEP", "=== Снятие изоляции WSL2 (восстановление прямого доступа) ===")]
    if full:
        lines.append(("INFO", "Полная очистка: /etc/nftables.conf, скрипт автозагрузки и строка в /etc/wsl.conf."))
    lines.append(("SUCCESS", "✓ Сетевая изоляция снята. Прямой доступ к интернету в WSL2 восстановлен."))

    def eff(w):
        w["isolated"] = False
        w["dns"], w["leak"], w["verdict"] = None, None, ""
    return _start(state, "remove", port, lines, True, {"full_clean": full}, eff)


@sb_op("wsl.log")
def wsl_log(state, args):
    _advance(state)
    w = _st(state)
    try:
        since = int(args.get("since") or 0)
    except (TypeError, ValueError):
        since = 0
    return {"seq": w["seq"], "epoch": w["epoch"], "lines": [dict(x) for x in w["lines"] if x["seq"] > since],
            "jobs": [_public_job(j) for j in w["jobs"]], "busy": w["busy"]}


@sb_op("wsl.clear_log")
def wsl_clear_log(state, args):
    _advance(state)
    w = _st(state)
    w["lines"] = []
    return {"seq": w["seq"]}


@sb_op("wsl.sandbox")
def wsl_sandbox(state, args):
    """Mock control: {reset: true} -> this tab's demo state only (new epoch: the backend poller starts over)."""
    if args.get("reset"):
        state["wsl"] = seed()
    return {"epoch": _st(state)["epoch"]}
