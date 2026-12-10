#!/usr/bin/env python3
"""Mod "chains" (Цепочки): pure headless daemon for proxy chains and its Watcher
(chains_model.py, chain_strip.py, vless2socks/chain_runtime.py; MODS_CONTRACT.md "# Mod chains").

Single instance by the control port 10196 (V2S_MOD_PORT_CHAINS), one connection = one thread:
PING ("OK" / "QUITTING"), VERSION, QUIT, REFRESH, SHOW, SHOW_TK, FOCUS <chain id> (opens the web UI),
EVENT <name> <json> (backup_restored), NEW <app sys> <proxy sid> (-> {"ok": true, "id": "chain-3"}),
START <id> / STOP <id> (-> OK / ERR <reason>), RESTART <id>... (-> {"ok": true, "queued": [...], "unknown": [...]}),
STATE (-> JSON of the last checks), CLAIMS (-> exclusive bridge claims), LOG [n] (-> {"ok": true, "lines": [...]}),
CHECK <chain id> <index> (-> {"ok": bool}; index -1 - the whole chain),
VIEWS (-> {"ok": true, "views": [...]}: cached up to 30 s), VIEW <chain id> (-> {"ok": true, "view": {...}}).

    pythonw mods/chains/main.py [--background]   (or: vless2socks.exe --mod chains [--background])
"""

from __future__ import annotations

import atexit
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

if getattr(sys, "frozen", False):
    HERE = Path(sys.executable).resolve().parent
    MOD_DIR = HERE / "mods" / "chains"
else:
    MOD_DIR = Path(__file__).resolve().parent
    HERE = MOD_DIR.parent.parent
for _p in (str(HERE), str(MOD_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import chain_strip  # noqa: E402
import chains_host  # noqa: E402
import chains_model  # noqa: E402
import chains_texts  # noqa: E402
import chains_watcher  # noqa: E402
import mod_host  # noqa: E402
import settings_manager  # noqa: E402
from chains_texts import t  # noqa: E402
from vless2socks import ephemeral_guard  # noqa: E402
from vless2socks.ipc_server import env_port, mod_port_var  # noqa: E402

MOD_ID = "chains"
APP_ID = "vless2socks.ChainsConsole"
CONSOLE_PORT = env_port(mod_port_var(MOD_ID), 10196)
CONTROL_MAX = 64 * 1024
CONTROL_READ_S = 2.0
VIEWS_CACHE_MAX_S = 30.0          # the cached VIEWS reply (same revision, nodes and state) is reused this long at most
WATCH_S = 2.0                     # mtime poll of settings.json
NODES_EVERY = 2                   # NODE_LIST every this many watch ticks
WEBUI_TAB = "chains"
EXIT_GRACE_S = 12.0               # after QUIT: forced exit within this, whatever probe threads remain

LOG: list[str] = []
LOG_MAX_BYTES = 2 * 1024 * 1024   # logs/chains.log: rotated at 2 MB, 4 old files kept
LOG_KEEP = 4
_log_lock = threading.Lock()
_INSTANCE: Optional["mod_host.InstanceLock"] = None   # the instance lock of this copy (main(); tests: None)


def settings_file() -> Path:
    return Path(settings_manager.SETTINGS_FILE)


def log_file() -> Path:
    """logs/chains.log next to settings.json (a test run: its temp folder)."""
    return settings_file().parent / "logs" / "chains.log"


def _rotate(path: Path) -> None:
    for i in range(LOG_KEEP - 1, 0, -1):
        older = path.with_name(f"{path.name}.{i}")
        if older.exists():
            older.replace(path.with_name(f"{path.name}.{i + 1}"))
    path.replace(path.with_name(f"{path.name}.1"))


def log(msg: str) -> None:
    """Memory (the last 200 lines: LOG command) and logs/chains.log (survives restarts; no secrets are logged by
    the callers). A failed write never breaks the caller."""
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    try:
        with _log_lock:
            LOG.append(line)
            del LOG[:-200]
            path = log_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
                _rotate(path)
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d')} {line}\n")
    except Exception:
        pass


def code_stamp(mod_dir: Optional[Path] = None) -> str:
    """Newest mtime of the mod's *.py (same rule as mod_host.code_stamp)."""
    try:
        return str(int(max(f.stat().st_mtime for f in (mod_dir or MOD_DIR).rglob("*.py"))))
    except (OSError, ValueError):
        return "0"


CODE_STAMP = code_stamp()


def send_console(cmd: str, timeout: float = 1.0) -> Optional[str]:
    try:
        with socket.create_connection(("127.0.0.1", CONSOLE_PORT), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(f"{cmd}\n".encode("utf-8"))
            return s.recv(64).decode(errors="replace").strip()
    except OSError:
        return None


def webui_dist_dirs(frozen: Optional[bool] = None) -> list[Path]:
    """Where the built SPA (index.html) may be: frozen - <exe dir>/webui/dist, sys._MEIPASS/webui/dist."""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if frozen:
        out = [Path(sys.executable).resolve().parent / "webui" / "dist"]
        if getattr(sys, "_MEIPASS", None):
            out.append(Path(sys._MEIPASS) / "webui" / "dist")
        return out
    return [HERE / "webui_proto" / "frontend" / "dist"]


def webui_command(frozen: Optional[bool] = None, root: Optional[Path] = None) -> tuple:
    """(argv, None) to start the web window, or (None, (text key, path)) when it cannot start.

    frozen - ``<exe> --webui chains``; dev - ``<pythonw of webui_proto/.venv or .venv> webui_proto/backend/
    app_window.py --mode live``."""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if frozen:
        if not any((d / "index.html").is_file() for d in webui_dist_dirs(True)):
            return None, ("webui_no_dist", str(webui_dist_dirs(True)[0]))
        return [sys.executable, "--webui", WEBUI_TAB], None
    root = HERE if root is None else Path(root)
    script = root / "webui_proto" / "backend" / "app_window.py"
    dist = root / "webui_proto" / "frontend" / "dist"
    candidates = [root / "webui_proto" / ".venv" / "Scripts" / "pythonw.exe",
                  root / ".venv" / "Scripts" / "pythonw.exe"]
    exe = next((p for p in candidates if p.is_file()), None)
    if exe is None:
        return None, ("webui_no_python", str(candidates[0]))
    if not script.is_file():
        return None, ("webui_failed", str(script))
    if not (dist / "index.html").is_file():
        return None, ("webui_no_dist", str(dist))
    return [str(exe), str(script), "--mode", "live"], None


def open_webui(popen=None, frozen: Optional[bool] = None, root: Optional[Path] = None,
               focus: str = "") -> tuple[bool, str]:
    """Start the web UI window (a separate process), never wait on it. Returns (started, status text)."""
    try:
        from host_web import launch as _web_launch
        if focus:
            route = _web_launch.mod_route(MOD_ID, focus)
            ok, msg = _web_launch.open_main_webui(route=route, popen=popen, frozen=frozen, root=root)
        else:
            ok, msg = _web_launch.open_chains_webui(popen=popen, frozen=frozen, root=root)
        log(f"webui: {'started' if ok else 'failed'} ({msg})" + (f" focus={focus}" if focus else ""))
        return ok, msg
    except Exception as exc:
        log(f"webui: host_web.launch fallback ({type(exc).__name__}: {exc})")
    cmd, err = webui_command(frozen=frozen, root=root)
    if cmd is None:
        key, path = err
        return False, (t(key, path=path) if key != "webui_failed" else t(key, err=path))
    popen = popen or subprocess.Popen
    flags = 0
    if sys.platform == "win32":
        flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    cwd = Path(cmd[0]).parent if (frozen if frozen is not None else getattr(sys, "frozen", False)) else \
        (HERE if root is None else Path(root))
    try:
        popen(cmd, cwd=str(cwd), close_fds=True, creationflags=flags,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        log(f"webui: start failed: {exc}")
        return False, t("webui_failed", err=exc)
    log(f"webui: started {cmd}")
    return True, t("webui_started")


def _mtime(path: Path) -> Optional[tuple]:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def load_apps() -> Optional[dict]:
    try:
        import apps_model
        return apps_model.load()
    except Exception as e:
        log(f"apps: {e}")
        return None


def nodes_key(nodes: Optional[list]) -> str:
    """Signature of the fields of NODE_LIST shown in chain views."""
    if nodes is None:
        return "-"
    return json.dumps([[n.get("sid"), n.get("name"), n.get("port"), bool(n.get("running")), n.get("proto")]
                       for n in nodes], ensure_ascii=False)


def new_chain_hops(apps_data: Optional[dict], nodes: Optional[list], app_sys: str, sid: str) -> tuple[list, str]:
    """Hops of NEW <app sys> <proxy sid>: hop 1 = the app's vless group when it has one, else the first running
    VLESS proxy; hop 2 = the proxy. ([], reason) when it cannot be built."""
    _, app, sub = chains_model._group_sub(apps_data, f"{app_sys}.vless")
    if app is None:
        _inst, app = chains_model._app(apps_data, app_sys)
        if app is None:
            return [], "no such app"
    if sub is not None:
        first = chains_model.hop("group", f"{app_sys}.vless")
    else:
        node = next((n for n in nodes or [] if n.get("proto") == "vless" and n.get("running")
                     and n.get("sid") and n.get("sid") != sid), None)
        if node is None:
            return [], "no running VLESS proxy for bridge1"
        first = chains_model.hop("proxy", str(node["sid"]))
    if not sid:
        return [], "no proxy"
    return [first, chains_model.hop("proxy", sid)], ""


def view_dict(chain: dict, data: dict, apps: Optional[dict], nodes: list, state: dict) -> dict:
    """The view of the card of `chain` as JSON-safe dict (VIEW / VIEWS): chain_strip.view_to_dict + service,
    system_tun, tun_bypass, (system_tun_label), owner, users, auto. No secrets: names, refs, ports, check results only."""
    d = chain_strip.view_to_dict(chain_strip.view_of(chain, state, nodes, apps, data=data))
    d["service"] = chains_model.is_service(chain)
    d["system_tun"] = chains_model.is_system_tun(chain)
    d["tun_bypass"] = chains_model.tun_bypass(chain)
    if d["system_tun"]:
        d["system_tun_label"] = chains_model.system_tun_label(chain)
    d["owner"] = str(chain.get("owner") or "")
    d["users"] = chains_model.users(apps, str(chain.get("id") or ""))
    d["auto"] = bool(chain.get("auto"))
    return d


def _quiet(fn: Callable[[], Any]) -> None:
    try:
        fn()
    except Exception as e:
        log(f"{getattr(fn, '__name__', 'job')}: {type(e).__name__}: {e}")


def _set_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


class ChainsConsole:
    """Headless daemon for the chains mod: TCP control server, Watcher, settings watch, ephemeral guard."""

    def __init__(self, background: bool = False, host=None, watcher=None,
                 start_server: bool = True, start_workers: bool = True) -> None:
        self._quitting = False
        self._quit_done = False
        self._stop_event = threading.Event()
        self._lock = threading.RLock()
        self.background = background
        self.host = host or chains_host.HostAPI()
        self.watcher = watcher or chains_watcher.Watcher(self.host, on_change=self._watcher_changed, log=log)
        self.data = chains_model.load()
        self._data_json = _dump(self.data)
        self.apps = load_apps()
        self._apps_json = _dump(self.apps)
        self.nodes: Optional[list] = None
        self._nodes_key = "-"
        self._snap_cache: Optional[tuple] = None
        self._views_cache: Optional[tuple] = None
        self._srv: Optional[socket.socket] = None

        if start_server:
            self._start_server()             # first: a taken port (second start) fails before any worker/watcher
        _set_app_id()
        if start_workers:
            self._start_workers()

    def _bg(self, fn: Callable[[], Any], name: str = "chains-bg") -> None:
        threading.Thread(target=lambda: _quiet(fn), daemon=True, name=name).start()

    def _watcher_changed(self) -> None:
        """Watcher callback on probe result updates; VIEWS / VIEW compute state_key directly from watcher.snapshot()."""
        return None

    def _start_workers(self) -> None:
        def watch():
            stamp = _mtime(settings_file())
            tick = 0
            while not self._quitting:
                try:
                    now = _mtime(settings_file())
                    if now != stamp:
                        stamp = now
                        self.reload(outside=True)
                    if tick % NODES_EVERY == 0:
                        self.fetch_nodes()
                except Exception as e:
                    log(f"watch: {e}")
                tick += 1
                if self._stop_event.wait(WATCH_S):
                    return

        self._start_watcher()
        threading.Thread(target=watch, daemon=True, name="chains-watch").start()
        try:                                 # 19.11.2026: the ephemeral port guard (one per machine: this mod)
            ephemeral_guard.start(on_pressure=self._ephemeral_pressure, log=log)
        except Exception as e:
            log(f"ephemeral guard: {e}")

    def _ephemeral_pressure(self, report: dict) -> None:
        """ephemeral_guard (19.11.2026): at critical (90 % of the dynamic ports) restart the greediest chain xray the
        standard way (Watcher.restart_chains); also at warn / act if a single chain xray holds >= RUNAWAY_CULPRIT_PORTS
        (a runaway port storm like chain-30 holding 13k+ rows while overall pct is below 90 %). One chain per call, the
        same chain at most every 15 min; xray-direct :NNNN belongs to gui.py and is only reported."""
        level = str(report.get("level") or "")
        if level not in ("warn", "act", "critical"):
            return
        watcher = getattr(self, "watcher", None)
        if watcher is None:
            return
        now = time.monotonic()
        last = self.__dict__.setdefault("_eph_restart_at", {})
        runaway_min = int(getattr(ephemeral_guard, "RUNAWAY_CULPRIT_PORTS", 3000))
        for c in report.get("culprits") or []:
            role = str(c.get("role") or "")
            if not role.startswith("chain-"):
                continue
            ports = int(c.get("ports") or 0)
            if level != "critical" and ports < runaway_min:
                continue
            cid = role.split(".", 1)[0]      # chain-35.front / chain-35.unit-2 -> chain-35
            if now - last.get(cid, -1e9) < 900:
                continue
            last[cid] = now
            watcher.restart_chains([cid], why=f"reason=ephemeral: {report.get('pct')}% ports ({level}), {role} pid "
                                              f"{c.get('pid')} holds {ports}")
            break

    def _start_watcher(self) -> None:
        """The Watcher (kill_orphans, the chains) starts only after the previous copy of the mod is gone (17.11.2026:
        after QUIT the old copy frees the control port at once but stops its chains for up to ~20 s more - sharing
        the pid / config files of runtime/mods/chains/* and the chain ports with this one). The instance lock
        (mod_host.InstanceLock, set by main(); tests: None) is taken here - the control port is already ours - and
        waited for in a thread: PING / VIEWS answer meanwhile."""
        lock = _INSTANCE
        if lock is None:
            self.watcher.start()
            return
        try:
            lock.take()
        except Exception as e:
            log(f"instance lock: {type(e).__name__}: {e}")
        if lock.previous is None:
            self.watcher.start()
            return

        def after_previous():
            lock.wait_previous()
            if self._quitting:
                return
            self.watcher.start()

        threading.Thread(target=lambda: _quiet(after_previous), daemon=True, name="chains-wait-previous").start()

    # ── data ──
    def reload(self, outside: bool = False) -> None:
        """Re-read settings.json "chains" and "apps" from any thread."""
        data = chains_model.load()
        apps = load_apps()
        text, apps_text = _dump(data), _dump(apps)
        with self._lock:
            if text == self._data_json and apps_text == self._apps_json:
                return
            changed = text != self._data_json
            self.data, self._data_json = data, text
            self.apps, self._apps_json = apps, apps_text
            self._snap_cache = None
            self._views_cache = None
        if outside and changed:
            log("reload: settings changed outside")
        self.watcher.wake()

    def fetch_nodes(self) -> None:
        """Poll host NODE_LIST from any thread."""
        nodes = self.host.node_list()
        key = nodes_key(nodes)
        with self._lock:
            if nodes is not None and nodes != self.nodes:
                self.nodes = nodes
                self._views_cache = None
            self._nodes_key = key

    def refresh_once(self) -> None:
        def work():
            self.reload()
            self.fetch_nodes()
        self._bg(work, "chains-refresh")

    def commit(self) -> None:
        """Store data merged with outside changes, notify host + mod apps (REFRESH), wake Watcher."""
        with self._lock:
            if self.nodes:
                chains_model.refresh(self.data, self.nodes, self.apps)
            try:
                base = json.loads(self._data_json)
            except (TypeError, ValueError):
                base = None
            if isinstance(base, dict):
                self.data = chains_model.save_merged(base, self.data, prefer="mine")
            else:
                self.data = chains_model.save(self.data)
            self._data_json = _dump(self.data)
            self._snap_cache = None
            self._views_cache = None
        self._bg(lambda: chains_model.notify(MOD_ID), "chains-notify")
        self.watcher.wake()

    def chain(self, cid: str) -> Optional[dict]:
        with self._lock:
            return chains_model.find(self.data, cid)

    def node_title(self, sid: str) -> str:
        """The user's name of a node (NODE_LIST), its sid when unknown."""
        with self._lock:
            nodes, apps = self.nodes or [], self.apps
        return chains_model.hop_title({"kind": "proxy", "ref": str(sid or "")}, nodes, apps)

    def state(self) -> dict:
        try:
            return self.watcher.snapshot().get("chains", {})
        except Exception:
            return {}

    # ── web UI launch (headless: no Tk window) ──
    def show(self) -> None:
        ok, text = open_webui()
        if not ok:
            log(f"show: {text}")

    def focus_chain(self, cid: str) -> None:
        ok, text = open_webui(focus=cid)
        if not ok:
            log(f"focus({cid}): {text}")

    # ── control port ──
    def new_for_app(self, app_sys: str, sid: str) -> dict:
        """NEW <app sys> <proxy sid>: create a chain for an application."""
        with self._lock:
            self.apps = load_apps()
            self._apps_json = _dump(self.apps)
            hops, why = new_chain_hops(self.apps, self.nodes, app_sys, sid)
            if not hops:
                return {"ok": False, "error": why}
            _inst, app = chains_model._app(self.apps, app_sys)
            chain = chains_model.new_chain(self.data, hops=hops, owner=app_sys, nodes=self.nodes or [],
                                           apps_data=self.apps, app_name=(app or {}).get("name", ""))
            self.commit()
            return {"ok": True, "id": chain["id"]}

    def _view_snapshot(self) -> tuple:
        """(data, apps, nodes, state) for VIEW / VIEWS."""
        data, apps, nodes, _key = self._parsed_snapshot()
        return data, apps, nodes, self.state()

    def _parsed_snapshot(self) -> tuple:
        """(data, apps, nodes, key) cached by committed JSON revision so VIEWS polls skip repeated json.loads."""
        with self._lock:
            data_json, apps_json, nodes = self._data_json, self._apps_json, self.nodes
            cached = self._snap_cache
            if cached is not None and cached[0] == data_json and cached[1] == apps_json:
                data, apps = cached[2], cached[3]
            else:
                try:
                    data = json.loads(data_json)
                except (TypeError, ValueError):
                    data = {"chains": []}
                try:
                    apps = json.loads(apps_json)
                except (TypeError, ValueError):
                    apps = None
                data = data if isinstance(data, dict) else {"chains": []}
                self._snap_cache = (data_json, apps_json, data, apps)
            key = (data_json, apps_json, nodes)          # held: no id() reuse
            return data, apps, list(nodes or []), key

    def _views_reply(self) -> str:
        """The VIEWS line. Cached by (the parsed revision, the NODE_LIST list object, the language, the state) for up to
        VIEWS_CACHE_MAX_S: an idle mod answers the WebUI's poll every second without view_of over all cards."""
        data, apps, nodes, key = self._parsed_snapshot()
        state = self.state()
        try:                                             # + the language: the texts of the views follow it at once
            state_key = json.dumps([chains_texts.settings_language(), state], sort_keys=True, ensure_ascii=False,
                                   default=str)
        except Exception:
            state_key = None
        now = time.monotonic()
        with self._lock:
            cached = self._views_cache
            if (key is not None and state_key is not None and cached is not None and cached[0][0] == key[0]
                    and cached[0][1] == key[1] and cached[0][2] is key[2] and cached[1] == state_key
                    and now - cached[2] < VIEWS_CACHE_MAX_S):
                return cached[3]
        chains = [c for c in data.get("chains") or [] if isinstance(c, dict)]
        views = [self.view_dict(c, data, apps, nodes, state) for c in chains]
        reply = json.dumps({"ok": True, "views": views}, ensure_ascii=False)
        if key is not None and state_key is not None:
            with self._lock:
                self._views_cache = (key, state_key, now, reply)
        return reply

    def view_dict(self, chain: dict, data: dict, apps, nodes: list, state: dict) -> dict:
        return view_dict(chain, data, apps, nodes, state)

    def control_reply(self, line: str) -> str:
        """One line of the control port -> the answer."""
        verb, _, rest = line.strip().partition(" ")
        verb = verb.upper()
        rest = rest.strip()
        if verb == "PING":                               # a copy that is closing is not alive
            return "QUITTING" if self._quitting else "OK"
        if verb == "VERSION":
            return CODE_STAMP
        if verb in ("SHOW", "SHOW_TK"):
            self._bg(self.show, "chains-show")
            return "OK"
        if verb == "QUIT":
            self._begin_quit()                           # the port is free now, before stopping chains
            self._bg(self.quit, "chains-quit-trigger")
            return "OK"
        if verb == "REFRESH":
            self.refresh_once()
            return "OK"
        if verb == "FOCUS":
            cid = rest
            self._bg(lambda: self.focus_chain(cid) if cid else self.show(), "chains-focus")
            return "OK"
        if verb == "NEW":
            parts = rest.split()
            if len(parts) != 2:
                return json.dumps({"ok": False, "error": "usage: NEW <app sys> <proxy sid>"})
            try:
                return json.dumps(self.new_for_app(parts[0], parts[1]), ensure_ascii=False)
            except Exception as e:
                return json.dumps({"ok": False, "error": str(e) or type(e).__name__}, ensure_ascii=False)
        if verb in ("START", "STOP"):
            cid = rest
            if chains_model.find(chains_model.load(), cid) is None:
                return "ERR no such chain"
            if verb == "START":
                self.watcher.manual_start(cid)
            else:
                self.watcher.manual_stop(cid)
            return "OK"
        if verb == "RESTART":                            # RESTART <cid> [<cid> ...]
            ids = rest.split()
            if not ids:
                return json.dumps({"ok": False, "error": "usage: RESTART <chain id> [<chain id> ...]"})
            known = {str(c.get("id")) for c in chains_model.load().get("chains") or [] if isinstance(c, dict)}
            queued = self.watcher.restart_chains([c for c in ids if c in known])
            return json.dumps({"ok": True, "queued": queued, "unknown": [c for c in ids if c not in known]},
                              ensure_ascii=False)
        if verb == "STATE":
            return json.dumps(self.state(), ensure_ascii=False)
        if verb == "CLAIMS":                             # exclusive bridges over every chain
            b = getattr(self.watcher, "bridges", None)
            if b is None:
                return json.dumps({"ok": False})
            runs = {}
            for cid, run in list(getattr(getattr(self.watcher, "units", None), "runs", {}).items()):
                runs[cid] = {u.uid: {"ref": u.ref, "via": u.via} for u in list(run.units.values())}
            return json.dumps({"ok": True, "held": {s: list(v) for s, v in b.snapshot().items()},
                               "reserved": {s: list(v) for s, v in b.reservations().items()}, "units": runs},
                              ensure_ascii=False)
        if verb == "LOG":                                # LOG [n]: the last n lines (default 50) of the mod's log
            try:
                n = max(1, min(200, int(rest or 50)))
            except ValueError:
                n = 50
            with _log_lock:
                lines = list(LOG[-n:])
            return json.dumps({"ok": True, "lines": lines, "file": str(log_file())}, ensure_ascii=False)
        if verb == "CHECK":                              # CHECK <chain id> <index>: waits for the probe
            parts = rest.split()
            try:
                cid, index = parts[0], int(parts[1])
            except (IndexError, ValueError):
                return json.dumps({"ok": False, "error": "usage: CHECK <chain id> <index>"})
            if chains_model.find(chains_model.load(), cid) is None:
                return json.dumps({"ok": False, "error": "no such chain"})
            try:
                ok = bool(self.watcher.check_hop(cid, index))
            except Exception as e:
                return json.dumps({"ok": False, "error": str(e) or type(e).__name__}, ensure_ascii=False)
            return json.dumps({"ok": ok})
        if verb in ("VIEWS", "VIEW"):                    # the view of the cards
            if verb == "VIEW" and not rest:
                return json.dumps({"ok": False, "error": "usage: VIEW <chain id>"})
            try:
                if verb == "VIEWS":
                    return self._views_reply()
                data, apps, nodes, state = self._view_snapshot()
                chains = [c for c in data.get("chains") or [] if isinstance(c, dict)]
                chain = chains_model.find({"chains": chains}, rest)
                if chain is None:
                    return json.dumps({"ok": False, "error": "no such chain"})
                return json.dumps({"ok": True, "view": self.view_dict(chain, data, apps, nodes, state)},
                                  ensure_ascii=False)
            except Exception as e:
                return json.dumps({"ok": False, "error": str(e) or type(e).__name__}, ensure_ascii=False)
        if verb == "EVENT":
            name, _, body = rest.partition(" ")
            try:
                data = json.loads(body) if body.strip() else {}
            except ValueError:
                data = {}
            self.on_event(name, data if isinstance(data, dict) else {})
            return "OK"
        return "UNKNOWN"

    def on_event(self, name: str, data: dict) -> None:
        if name == "backup_restored":                    # settings.json was replaced under us
            log("event: backup_restored")
            self.refresh_once()

    # ── lifecycle ──
    def _begin_quit(self) -> None:
        """_quitting first (PING -> QUITTING), then the control port closed at once - not after the chains stopped."""
        self._quitting = True
        srv = self._srv
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass

    def quit(self) -> None:
        self._begin_quit()
        with self._lock:
            if self._quit_done:
                self._stop_event.set()
                return
            self._quit_done = True
        log("quit: control port closed, stopping the chains")
        units = getattr(self.watcher, "units", None)     # the unit loops end now, not when stop_all gets the lock
        for run in list((getattr(units, "runs", None) or {}).values()):
            try:
                run.stop.set()
            except Exception:
                pass
        stopper = threading.Thread(target=lambda: _quiet(self.watcher.stop), daemon=True, name="chains-quit")
        stopper.start()
        stopper.join(8.0)                                # every chain process of this mod goes down with it
        if stopper.is_alive():                           # a long step holds the watcher's lock: main() exits hard
            log("quit: the chains are still stopping after 8 s - the process ends anyway (a new copy kills the rest)")
        self._stop_event.set()

    def run(self) -> None:
        """Headless main loop: block until quit() sets _stop_event (or Ctrl+C)."""
        try:
            while not self._stop_event.wait(timeout=1.0):
                pass
        except KeyboardInterrupt:
            self.quit()

    def _start_server(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", CONSOLE_PORT))
        srv.listen(16)
        self._srv = srv

        def serve():
            while not self._quitting:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=self._serve_connection, args=(conn,), daemon=True,
                                 name="chains-control").start()

        threading.Thread(target=serve, daemon=True, name="chains-ipc").start()

    def _serve_connection(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(CONTROL_READ_S)
                buf = b""
                while b"\n" not in buf and len(buf) < CONTROL_MAX:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                try:
                    reply = self.control_reply(buf.decode("utf-8", errors="replace"))
                except Exception as e:
                    log(f"control: {type(e).__name__}: {e}")
                    reply = "UNKNOWN"
                conn.sendall(f"{reply}\n".encode("utf-8"))
            except OSError:
                pass


def _exit_soon(grace: float, lock=None) -> None:
    """17.11.2026: after QUIT the old copy lived on for minutes - the interpreter shutdown waited for the probe
    executors of the unit loops. A daemon timer ends the process for sure; the xray left behind are killed by the
    next copy (kill_orphans, by their pid files) - which starts its Watcher only after this process is gone (the
    instance lock `lock`: released here, right before the forced exit; a normal exit releases it in atexit)."""
    def bye():
        time.sleep(grace)
        log(f"exit: still alive {grace:.0f} s after quit - forced exit")
        if lock is not None:
            _quiet(lock.release)
        os._exit(0)
    threading.Thread(target=bye, daemon=True, name="chains-exit").start()


def main(argv: Optional[list] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    background = "--background" in args
    if send_console("PING" if background else "SHOW") == "OK":
        return 0
    global _INSTANCE
    _INSTANCE = mod_host.InstanceLock(MOD_ID, log=log)   # taken once the control port is ours (_start_watcher)
    atexit.register(_INSTANCE.release)
    try:
        app = ChainsConsole(background=background)
    except OSError:                                      # port taken by a copy starting right now
        if not background:
            send_console("SHOW")
        return 0
    if not background:
        app._bg(app.show, "chains-show")
    app.run()
    _exit_soon(EXIT_GRACE_S, _INSTANCE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
