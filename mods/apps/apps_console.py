#!/usr/bin/env python3
"""Mod "apps" (Приложения): pure headless daemon for the per-application TUN and its Watcher.

Runs without any GUI/Tkinter dependency. Exposes the single-instance TCP control port
10197 (V2S_MOD_PORT_APPS), one connection = one thread:
    PING, VERSION, QUIT, REFRESH, SHOW, SHOW_TK, FOCUS <app_sys>,
    EVENT <name> <json> (backup_restored), WEB <json> (apps_web.py).

SHOW / SHOW_TK / FOCUS open the web UI of the main window on the apps mod route
via host_web.launch.open_main_webui(None, mod_route("apps", sys_name)).

    pythonw mods/apps/main.py [--background]   (or: vless2socks.exe --mod apps [--background])
"""

from __future__ import annotations

import json
import queue
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

if getattr(sys, "frozen", False):
    HERE = Path(sys.executable).resolve().parent
    MOD_DIR = HERE / "mods" / "apps"
else:
    MOD_DIR = Path(__file__).resolve().parent
    HERE = MOD_DIR.parent.parent
for _p in (str(HERE), str(MOD_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import apps_host  # noqa: E402
import apps_model  # noqa: E402
import apps_watcher  # noqa: E402
import mod_update  # noqa: E402
import settings_manager  # noqa: E402
from apps_texts import t  # noqa: E402

try:
    import chains_model  # noqa: E402
except ImportError:                              # an older build without the mod "chains"
    chains_model = None
from vless2socks.ipc_server import env_port, mod_port_var  # noqa: E402

MOD_ID = "apps"
APP_ID = "vless2socks.AppsConsole"
CONSOLE_PORT = env_port(mod_port_var(MOD_ID), 10197)
CONTROL_MAX = 64 * 1024
CONTROL_READ_S = 2.0
WATCH_S = 2.0                                   # mtime poll of settings.json
NODES_EVERY = 2                                 # NODE_LIST every this many watch ticks while web is active
TASK_EVERY = 30                                 # task_state (runs schtasks) every this many watch ticks
CHAINS_EVERY = 3                                # settings.json "chains" re-read cadence while web is active
WEB_ACTIVE_S = 30.0                             # active web polling window

LOG: list[str] = []


def log(msg: str) -> None:
    LOG.append(f"{time.strftime('%H:%M:%S')} {msg}")
    del LOG[:-200]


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
            s.sendall(f"{cmd}\n".encode())
            return s.recv(64).decode(errors="replace").strip()
    except OSError:
        return None


def settings_file() -> Path:
    return Path(settings_manager.SETTINGS_FILE)


def _mtime(path: Path) -> Optional[tuple]:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def _dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def _quiet(fn: Callable[[], Any]) -> None:
    try:
        fn()
    except Exception as e:
        log(f"{getattr(fn, '__name__', 'job')}: {type(e).__name__}: {e}")


class AppsConsole:
    """Pure headless daemon managing the apps Watcher, scheduler task, and TCP control server."""

    def __init__(self, background: bool = False, host=None, watcher=None) -> None:
        self._quitting = False
        self.background = bool(background)
        self._stop_event = threading.Event()
        self._job_event = threading.Event()
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self.host = host or apps_host.HostAPI()
        # the TUN manager is chosen in a thread (task_state runs schtasks): no TUN start before it is set
        self.watcher = watcher or apps_watcher.Watcher(None, self.host, on_change=self._watcher_changed, log=log)
        self.task = "unknown"                    # ok | mihomo_old | outdated | missing | unknown | busy
        self.nodes: Optional[list] = None
        self.data = apps_model.load()
        self._data_json = _dump(self.data)
        self.chains: dict = self._load_chains()
        self._chains_json = _dump(self.chains)
        self._web_seen = 0.0
        self._last_status = ""
        self._srv: Optional[socket.socket] = None
        self._start_server()                     # first: a taken port (second start) fails before starting workers
        self._start_workers()

    # ── job queue & main loop ──
    def _ui(self, fn: Callable[[], Any]) -> None:
        self._jobs.put(fn)
        ev = getattr(self, "_job_event", None)
        if ev is not None:
            ev.set()

    _on_tk = _ui

    def run_jobs(self) -> None:
        """Drain and execute queued daemon jobs (called by run() and tests)."""
        while True:
            try:
                fn = self._jobs.get_nowait()
            except queue.Empty:
                return
            self._job(fn)()

    @staticmethod
    def _job(fn: Callable[[], Any]) -> Callable[[], None]:
        def run() -> None:
            try:
                fn()
            except Exception as e:
                log(f"job: {type(e).__name__}: {e}")
        return run

    def _bg(self, fn: Callable[[], Any], name: str = "apps-bg") -> None:
        threading.Thread(target=lambda: _quiet(fn), daemon=True, name=name).start()

    def _watcher_changed(self) -> None:
        pass

    def run(self) -> None:
        """Block on the headless event loop, draining queued jobs until quit()."""
        while not self._stop_event.is_set():
            self.run_jobs()
            if self._stop_event.is_set():
                break
            self._job_event.wait(0.5)
            self._job_event.clear()
        self.run_jobs()

    def status(self, text: str) -> None:
        """Record latest status line (hooked by apps_web.attach to stream status to web UI)."""
        self._last_status = str(text or "")

    # ── background workers ──
    def _start_workers(self) -> None:
        lock = _INSTANCE                         # the control port is ours: the instance lock (main(); tests: None)
        if lock is not None:
            try:
                lock.take()
            except Exception as e:
                log(f"instance lock: {type(e).__name__}: {e}")

        def start_up() -> None:
            # Start TUN / watcher only after the previous copy exits so two copies never drive the TUN simultaneously.
            if lock is not None and lock.previous is not None:
                lock.wait_previous()
                if self._quitting:
                    return
            state = self._check_task()
            tun = apps_watcher.make_tun(lambda: state)
            if self.watcher.tun is None:
                self.watcher.tun = tun
            self.watcher.start()

        def watch() -> None:
            stamp = _mtime(settings_file())
            tick = 0
            was_active = False
            stop_ev = getattr(self, "_stop_event", None)
            while not self._quitting and (stop_ev is None or not stop_ev.is_set()):
                try:
                    now = _mtime(settings_file())
                    active = self._looked_at()
                    if active and not was_active:
                        tick = 0
                        self._recheck_task()
                    was_active = active
                    if now != stamp:
                        stamp = now
                        self.reload(outside=True)
                        self.reload_chains()
                    elif active and tick % CHAINS_EVERY == 0:
                        self.reload_chains()
                    if active and tick % NODES_EVERY == 0:
                        self.fetch_nodes()
                    if active and tick and tick % TASK_EVERY == 0:
                        self._recheck_task()
                except Exception as e:
                    log(f"watch: {e}")
                tick += 1
                if stop_ev is not None:
                    stop_ev.wait(WATCH_S)
                else:
                    time.sleep(WATCH_S)

        threading.Thread(target=lambda: _quiet(start_up), daemon=True, name="apps-start-up").start()
        threading.Thread(target=watch, daemon=True, name="apps-watch").start()

    def _looked_at(self) -> bool:
        """True while the web view has polled within WEB_ACTIVE_S (any thread)."""
        return time.monotonic() - float(getattr(self, "_web_seen", 0.0)) < WEB_ACTIVE_S

    # ── scheduler task (rights) ──
    def _check_task(self) -> str:
        from vless2socks import app_tun
        try:
            state = app_tun.task_state()
        except Exception as e:
            log(f"task_state: {e}")
            state = "missing"
        self.task = state
        return state

    def _recheck_task(self) -> None:
        """Detect external scheduler task changes without stopping a running TUN."""
        from vless2socks import app_tun
        was = self.task
        if was in ("busy", "unknown"):
            return
        try:
            state = app_tun.task_state()
        except Exception as e:
            log(f"task_state: {e}")
            return
        if state != was and self.task == was:
            self.task = state

    def install_task(self, work: Optional[Callable[[], None]] = None) -> None:
        self._task_job(work, removing=False)

    def remove_task(self, ask: Optional[Callable[[], bool]] = None,
                    work: Optional[Callable[[], None]] = None) -> None:
        if ask is not None and not ask():
            return
        self._task_job(work, removing=True)

    def _task_job(self, work: Optional[Callable[[], None]], removing: bool) -> None:
        if self.task == "busy":
            return
        from vless2socks import app_tun
        work = work or (app_tun.uninstall_task if removing else app_tun.install_task)
        self.task = "busy"

        def run() -> None:
            try:
                try:
                    if self.watcher.pause():
                        work()
                        msg = t("task_removed" if removing else "task_installed")
                    else:
                        msg = t("task_failed", error=t("task_tun_up"))
                except Exception as e:
                    msg = t("task_failed", error=str(e) or type(e).__name__)
                log(msg)
                state = self._check_task()
                self._ui(lambda: self.status(msg))
                self.watcher.set_tun(apps_watcher.make_tun(lambda: state))
            finally:
                self.watcher.resume()
        self._bg(run, "apps-task")

    # ── data reload ──
    def reload(self, outside: bool = False) -> None:
        """Any thread: re-read settings.json 'apps'."""
        data = apps_model.load()
        text = _dump(data)
        if text == self._data_json:
            return

        def apply() -> None:
            self.data = data
            self._data_json = text
            if outside:
                self.status(t("changed_outside"))
        self._ui(apply)
        self.watcher.wake()

    @staticmethod
    def _load_chains() -> dict:
        if chains_model is None:
            return {"chains": []}
        try:
            return chains_model.load()
        except Exception as e:
            log(f"chains: {e}")
            return {"chains": []}

    def reload_chains(self) -> None:
        """Any thread: re-read settings.json 'chains' (used by apps_web.traffic)."""
        if chains_model is None:
            return
        chains = self._load_chains()
        ctext = _dump(chains)
        if ctext == self._chains_json:
            return

        def apply() -> None:
            self.chains, self._chains_json = chains, ctext
        self._ui(apply)

    def fetch_nodes(self) -> None:
        """Any thread: fetch NODE_LIST from the host (used by apps_web.traffic and state)."""
        nodes = self.host.node_list()

        def apply() -> None:
            if nodes is not None:
                self.nodes = nodes
        self._ui(apply)

    def refresh_once(self) -> None:
        def work() -> None:
            self.reload()
            self.reload_chains()
            self.fetch_nodes()
        self._bg(work, "apps-refresh")

    # ── mod self-update ──
    def update_now(self, ask: Optional[Callable[[], bool]] = None, spawn=None) -> Optional[bool]:
        """Restart the mod via the detached helper so newer code on disk takes effect."""
        ok = mod_update.ask_and_restart(MOD_ID, None, t("update_btn"), t("update_ask"), True,
                                        ask=ask, spawn=spawn)
        if ok is not None:
            self.status(t("update_started") if ok else t("update_failed"))
        return ok

    # ── web UI opener ──
    def show_web(self, sys_name: str = "") -> None:
        """Open the main web UI navigated to the apps mod route (optionally focused on sys_name)."""
        def work() -> None:
            try:
                from host_web import launch as web_launch
                route = web_launch.mod_route(MOD_ID, sys_name)
                ok, msg = web_launch.open_main_webui(None, route)
                if not ok and msg:
                    log(f"webui: {msg}")
            except Exception as e:
                log(f"webui: {type(e).__name__}: {e}")
        self._bg(work, "apps-webui")

    # ── lifecycle / shutdown ──
    def _begin_quit(self) -> None:
        """Mark quitting and close the control port immediately so a replacement copy can bind right away."""
        self._quitting = True
        try:
            if self._srv is not None:
                self._srv.close()
        except (AttributeError, OSError):
            pass

    def quit(self) -> None:
        self._begin_quit()
        try:
            self.watcher.stop()
        except Exception:
            pass
        ev = getattr(self, "_stop_event", None)
        if ev is not None:
            ev.set()
        jev = getattr(self, "_job_event", None)
        if jev is not None:
            jev.set()

    # ── TCP control server ──
    def _start_server(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", CONSOLE_PORT))
        srv.listen(16)
        self._srv = srv

        def serve() -> None:
            while not self._quitting:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=self._serve_connection, args=(conn,), daemon=True,
                                 name="apps-control").start()
        threading.Thread(target=serve, daemon=True, name="apps-ipc").start()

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

    def control_reply(self, line: str) -> str:
        """Handle one line of the TCP control port."""
        verb, _, rest = line.strip().partition(" ")
        verb = verb.upper()
        if verb == "PING":
            return "QUITTING" if getattr(self, "_quitting", False) else "OK"
        if verb == "VERSION":
            return CODE_STAMP
        if verb in ("SHOW", "SHOW_TK"):
            self._ui(self.show_web)
            return "OK"
        if verb == "QUIT":
            self._begin_quit()
            self._ui(self.quit)
            return "OK"
        if verb == "REFRESH":
            self.refresh_once()
            return "OK"
        if verb == "FOCUS":
            sys_name = rest.strip()
            self._ui(lambda: self.show_web(sys_name))
            return "OK"
        if verb == "EVENT":
            name, _, body = rest.strip().partition(" ")
            try:
                data = json.loads(body) if body.strip() else {}
            except ValueError:
                data = {}
            self.on_event(name, data if isinstance(data, dict) else {})
            return "OK"
        if verb == "WEB":
            import apps_web
            refresh = getattr(self, "refresh_once", None)
            if not AppsConsole._looked_at(self) and callable(refresh):
                self._web_seen = time.monotonic()
                refresh()
            self._web_seen = time.monotonic()
            return apps_web.reply(self, rest, LOG, stale=lambda: mod_update.is_stale(CODE_STAMP, code_stamp))
        return "UNKNOWN"

    def on_event(self, name: str, data: dict) -> None:
        if name == "backup_restored":
            self.refresh_once()
            self._ui(lambda: self.status(t("backup_restored")))


_INSTANCE = None        # mod_host.InstanceLock of this copy (main(); tests: None)


def main(argv: Optional[list] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    background = "--background" in args
    if send_console("PING" if background else "SHOW") == "OK":
        return 0
    import atexit
    import mod_host
    global _INSTANCE
    _INSTANCE = mod_host.InstanceLock(MOD_ID, log=log)   # taken once the control port is ours (_start_workers)
    atexit.register(_INSTANCE.release)
    try:
        app = AppsConsole(background=background)
    except OSError:                                      # port taken by a copy starting right now
        if not background:
            send_console("SHOW")
        return 0
    if not background:
        app.show_web()
    try:
        app.run()
    except KeyboardInterrupt:
        app.quit()
    finally:
        _INSTANCE.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
