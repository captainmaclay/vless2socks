"""Watcher of mod "apps": keeps the TUN for applications up (apps_model.py, vless2socks/app_tun.py).

One step (`step()`, every INTERVAL s in its own thread and at once on `wake()`):
0. Paused (`pause()`: the scheduler task is being installed, its mihomo.exe must not run) -> nothing at all until
   `resume()`.
1. settings.json "apps" (apps_model.load). The Watcher button off (data["watcher"] false) -> a TUN this mod brought
   up is stopped, nothing else.
2. NODE_LIST of the host. None (the host does not answer) -> nothing changes (no start, no stop).
3. The proxies of the auto instances (apps_model.needed_sids) that are stopped (running false, not transitioning)
   are started through the host (NODE_START), at most once per START_GAP s per proxy. A proxy a chain reserved for
   its exit (NODE_LIST "reserved", MODS_CONTRACT.md "Fastest favorites with reserved exits") is never started and
   counts as unavailable: it is left out of the rules of the subgroups (`usable_nodes`).
4. The rules (apps_model.rules, with settings.json "chains": a chain subgroup gives the local ports of its chains -
   the chains themselves are kept up by the mod "chains", never here) -> AppRule; none -> the TUN is stopped. Otherwise, when the TUN is not
   running / starting or the rules changed since the last start (apps_model.signature), the TUN is (re)started -
   the ONLY TUN start of the mod - and its result is awaited in the background.
5. A failed start (or a TUN that did not come up) -> back off BACKOFF s (30, 60, 120, 300) before the next try;
   the text is in the state the window shows. A failure because the NETWORK is gone (16.11.2026: after sleep mihomo
   fails "[TUN] default interface lost by monitor" until Wi-Fi / the VPN tunnel is back - NET_ERRORS) is no back-off:
   state "net_wait", no start while no network interface is up (app_tun.list_interfaces), a try every step once one
   is (INTERVAL), the back-off counter is not raised - the TUN comes back seconds after the network does.
6. Egress (vless2socks/app_tun.py choose_egress / egress_problem, LeakGuard SPEC §11 item 10): the TUN never goes
   out through the physical adapter while a VPN client of app_tun.VPN_CLIENTS (Happ, Throne, ...) runs. A start
   refused for that (EgressUnsafe) is retried at once when the client's tunnel comes up (not after the back-off);
   a running TUN whose egress is not the tunnel of the highest-priority client that is up (the client started after
   the TUN) is restarted onto it.

All of it is testable with fakes: tun (status/start/stop/wait_started), host (node_list/node_start), load, clock,
spawn (runs the wait in a thread; tests run it inline).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

import apps_model

INTERVAL = 10.0
#: mihomo / helper texts of "no network right now" (sleep, Wi-Fi reconnect, the VPN tunnel re-created): no back-off
NET_ERRORS = ("default interface lost", "no available network interface", "network is unreachable",
              "no such network interface", "interface not found")


def is_net_error(text: str) -> bool:
    low = str(text or "").lower()
    return any(e in low for e in NET_ERRORS)


def network_up(ifs: Optional[list] = None) -> bool:
    """Is any network interface up besides our own TUN (a physical adapter or a VPN tunnel)? No data - True."""
    try:
        from vless2socks import app_tun
        ifs = app_tun.list_interfaces() if ifs is None else ifs
        tun_name = app_tun.TUN_NAME
    except Exception:
        return True
    if not ifs:
        return True
    return any(getattr(i, "up", False) and getattr(i, "alias", "") != tun_name
               and (getattr(i, "hardware", False) or _is_vpn(i)) for i in ifs)


def _is_vpn(nif) -> bool:
    try:
        from vless2socks import app_tun
        return any(c.owns(nif) for c in app_tun.vpn_clients())
    except Exception:
        return False


def system_tun_status() -> Optional[dict]:
    """Если системный TUN (v2s-system) включён и работает/запускается - вернуть его status(), иначе None.
    При активном системном TUN отдельный v2s-apps не поднимается: правила приложений выполняет сам v2s-system."""
    try:
        import settings_manager
        if not settings_manager.system_tun_enabled():
            return None
        from vless2socks import system_tun
        st = system_tun.manager().status(probe=False)
        if isinstance(st, dict) and st.get("state") in ("running", "starting"):
            return st
    except Exception:
        pass
    return None
START_GAP = 60.0
BACKOFF = (30.0, 60.0, 120.0, 300.0)
WAIT_START_S = 30.0
PAUSE_WAIT_S = 50.0                              # pause(): a start in progress (WAIT_START_S), then the stop itself
PAUSE_POLL_S = 0.2


def make_tun(task_state: Optional[Callable[[], str]] = None):
    """The TUN manager: through the scheduler task when it is usable (no UAC; an old mihomo in the protected folder
    still works), else the UAC way (UAC at every start - the window warns about it)."""
    from vless2socks import app_tun
    state = (task_state or app_tun.task_state)()
    return app_tun.AppTunManager(use_task=True) if state in app_tun.TASK_USABLE else app_tun.AppTunManager()


def app_rules(rule_list) -> list:
    from vless2socks.app_tun import AppRule
    return [AppRule(apps=list(r.apps), ports=list(r.ports), group=r.group, label=r.label) for r in rule_list]


def load_chains() -> Optional[dict]:
    """settings.json "chains" (chains_model.load); None when the chains model is not there (an older build)."""
    try:
        import chains_model
    except ImportError:
        return None
    return chains_model.load()


def usable_nodes(nodes: list) -> list:
    """NODE_LIST without the nodes a chain reserved (the host keeps them stopped and refuses to start them)."""
    return [n for n in nodes if not (isinstance(n, dict) and n.get("reserved"))]


def _spawn(fn: Callable[[], Any]) -> None:
    threading.Thread(target=fn, daemon=True, name="apps-tun-wait").start()


class Watcher:
    def __init__(self, tun, host, load: Callable[[], dict] = apps_model.load,
                 chains: Callable[[], Optional[dict]] = load_chains,
                 clock: Callable[[], float] = time.monotonic, sleep: Optional[Callable[[float], Any]] = None,
                 spawn: Callable[[Callable[[], Any]], Any] = _spawn, on_change: Optional[Callable[[], Any]] = None,
                 log: Optional[Callable[[str], Any]] = None,
                 system_tun: Optional[Callable[[], Optional[dict]]] = None) -> None:
        self.tun = tun
        self.host = host
        self.load = load
        self.load_chains = chains
        self.clock = clock
        self.sleep = sleep                       # only for tests of the loop; the loop waits on an Event
        self.spawn = spawn
        self.on_change = on_change
        self.log = log or (lambda msg: None)
        self.system_tun = system_tun or system_tun_status
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._owned = False                      # this mod brought the TUN up (and has not stopped it since)
        self._sig: Optional[list] = None         # signature of the rules of the last start
        self._delegated_sig: Optional[list] = None  # signature last delegated to system TUN (v2s-system)
        self._started_at: dict[str, float] = {}  # sid -> clock of the last NODE_START
        self._fails = 0
        self._retry_at = 0.0
        self._waiting = False
        self._paused = False
        self._egress_wait = False                # the last start was refused: a VPN client is up without its TUN
        self._net_wait = False                   # the last start failed because the network is gone (NET_ERRORS)
        self.net_up: Callable[[], bool] = network_up   # tests put a fake here
        self.state: dict[str, Any] = {"result": "", "watcher": False, "tun": "stopped", "msg": "", "error": "",
                                      "retry_at": 0.0, "apps": [], "host": None, "nodes": None, "delegated": False}

    # ── state for the window ──
    def snapshot(self) -> dict:
        with self._lock:
            out = dict(self.state)
            out["retry_in"] = max(0, int(round(self._retry_at - self.clock()))) if self.state.get("error") else 0
            return out

    def _set(self, **kw) -> None:
        with self._lock:
            self.state.update(kw)
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    def set_tun(self, tun) -> None:
        """Another TUN manager (the scheduler task was installed or removed): a TUN of the old one is stopped
        (call from a background thread), the next step starts with the new one."""
        old = self.tun
        with self._lock:
            owned = self._owned
            self.tun = tun
            self._sig = None
            self._owned = False
            self._fails = 0
            self._retry_at = 0.0
        if owned and old is not None and old is not tun:
            try:
                old.stop()
            except Exception as e:
                self.log(f"stop old TUN: {e}")
        self.wake()

    # ── pause: the scheduler task is being installed ──
    def pause(self, wait: float = PAUSE_WAIT_S) -> bool:
        """No step does anything until resume(); the TUN of this mod is stopped. Call from a background thread: it
        waits, without holding the lock the window reads the state under. True when the TUN is down, False when it
        is still up after `wait` s (or is not this mod's: it is left alone) - its mihomo.exe cannot be replaced."""
        deadline = time.monotonic() + wait
        nap = self.sleep or time.sleep
        with self._lock:                            # a step in progress ends first
            self._paused = True
        self._set(result="paused")
        # A start in progress first: the helper deletes an old stop file when it comes up, so a stop now could be lost
        while self._waiting and time.monotonic() < deadline:
            nap(PAUSE_POLL_S)
        with self._lock:
            tun, owned = self.tun, self._owned
            self._owned = False
            self._sig = None
        if owned and tun is not None:
            try:
                tun.stop()
            except Exception as e:
                self.log(f"TUN stop: {e}")
        state, msg = self._tun_state()
        while owned and state in ("running", "starting") and time.monotonic() < deadline:
            nap(PAUSE_POLL_S)
            state, msg = self._tun_state()
        down = state not in ("running", "starting")
        if owned and not down:
            with self._lock:
                self._owned = True                  # still ours: a later stop must reach it
        self._set(result="paused", tun=state, msg=msg, error="")
        return down

    def resume(self) -> None:
        """After pause(), whatever came of the installation: the next step goes on as usual, without a back-off."""
        with self._lock:
            self._paused = False
            self._fails = 0
            self._retry_at = 0.0
        self.wake()

    # ── one step ──
    def _stop_tun(self) -> None:
        try:
            self.tun.stop()
        except Exception as e:
            self.log(f"TUN stop: {e}")
        self._owned = False
        self._sig = None

    def _tun_state(self) -> tuple[str, str]:
        try:
            st = self.tun.status()
            return str(st.state), str(getattr(st, "msg", "") or "")
        except Exception as e:
            return "stopped", str(e)

    def _egress_problem(self) -> str:
        """Why the running TUN must be restarted because of its egress (app_tun.egress_problem: a VPN tunnel came up,
        or the egress is the physical adapter while a VPN client runs); "" - keep it. Fakes without it - ""."""
        fn = getattr(self.tun, "egress_problem", None)
        if not callable(fn):
            return ""
        try:
            return str(fn() or "")
        except Exception as e:
            self.log(f"egress check: {e}")
            return ""

    def _egress_ready(self) -> bool:
        """After an EgressUnsafe refusal: has a tunnel of a VPN client come up (then retry at once)?"""
        try:
            from vless2socks import app_tun
            return bool(app_tun.vpn_tunnel())
        except Exception:
            return False

    def _notify_host_refresh(self) -> None:
        """Сообщить хосту (REFRESH), чтобы v2s-system сразу обновил правила приложений без ожидания тика."""
        fn = getattr(self.host, "refresh", None)
        if callable(fn):
            try:
                fn()
            except Exception as e:
                self.log(f"REFRESH: {e}")

    def step(self) -> str:
        """One pass; returns what it did: paused, off, host_down, empty, delegated, kept, backoff, started, error, waiting."""
        with self._lock:
            if self._paused:
                state, msg = self._tun_state()
                self._set(result="paused", tun=state, msg=msg, delegated=False)
                return "paused"
            try:
                data = self.load()
            except Exception as e:
                self.log(f"load: {e}")
                return "error"
            if not data.get("watcher"):
                if self._owned:
                    self._stop_tun()
                if self._delegated_sig is not None:
                    self._delegated_sig = None
                    self._notify_host_refresh()
                self._fails, self._retry_at = 0, 0.0
                state, msg = self._tun_state()
                self._set(result="off", watcher=False, tun=state, msg=msg, error="", apps=[], delegated=False)
                return "off"

            nodes = self.host.node_list()
            if nodes is None:
                state, msg = self._tun_state()
                self._set(result="host_down", watcher=True, tun=state, msg=msg, host=False, delegated=False)
                return "host_down"
            self._start_stopped(data, nodes)

            try:
                chains = self.load_chains()
            except Exception as e:
                self.log(f"chains: {e}")
                chains = None
            rules = apps_model.rules(data, usable_nodes(nodes), chains=chains)
            if not rules:
                if self._owned:
                    self._stop_tun()
                if self._delegated_sig is not None:
                    self._delegated_sig = None
                    self._notify_host_refresh()
                state, msg = self._tun_state()
                self._fails, self._retry_at = 0, 0.0
                self._set(result="empty", watcher=True, tun=state, msg=msg, error="", apps=[], host=True,
                          nodes=nodes, delegated=False)
                return "empty"

            labels = [r.label for r in rules]
            sig = apps_model.signature(rules)
            sys_st = None
            try:
                sys_st = self.system_tun()
            except Exception as e:
                self.log(f"system_tun check: {e}")
            if isinstance(sys_st, dict) and sys_st.get("state") in ("running", "starting"):
                state, _ = self._tun_state()
                tun_name = str(sys_st.get("tun") or "v2s-system")
                if self._owned or state in ("running", "starting"):
                    self.log(f"TUN: активен системный TUN ({tun_name}) - отдельный v2s-apps остановлен")
                    self._stop_tun()
                self._fails, self._retry_at = 0, 0.0
                self._egress_wait, self._net_wait = False, False
                if sig != self._delegated_sig:
                    self._delegated_sig = sig
                    self.log(f"TUN ({tun_name}): " + "; ".join(f"{r.label} -> {r.ports}" for r in rules))
                    self._notify_host_refresh()
                self._set(result="delegated", watcher=True, tun=str(sys_st.get("state") or "running"),
                          msg=f"через системный TUN ({tun_name})", error="", net_wait=False,
                          apps=labels, host=True, nodes=nodes, delegated=True)
                return "delegated"
            self._delegated_sig = None

            state, msg = self._tun_state()
            if self._waiting:
                self._set(result="waiting", watcher=True, tun=state, msg=msg, apps=labels, host=True, nodes=nodes,
                          delegated=False)
                return "waiting"
            problem = ""
            if state in ("running", "starting") and sig == self._sig:
                problem = self._egress_problem() if state == "running" else ""
                if not problem:
                    self._set(result="kept", watcher=True, tun=state, msg=msg, apps=labels, host=True, nodes=nodes,
                              delegated=False)
                    return "kept"
                self.log(f"TUN: {problem} - restart")
            elif self._egress_wait and self._egress_ready():
                self._retry_at = 0.0             # the VPN tunnel came up: no need to wait for the back-off
            if not problem and self._net_wait and state not in ("running", "starting"):
                if not self.net_up():            # still no network: wait for it, no start, no error colour
                    self._set(result="net_wait", watcher=True, tun=state, msg=msg, apps=labels, host=True,
                              nodes=nodes, delegated=False)
                    return "net_wait"
                self._retry_at = 0.0             # the network is back: try at once
            if not problem and self.clock() < self._retry_at:
                self._set(result="backoff", watcher=True, tun=state, msg=msg, apps=labels, host=True, nodes=nodes,
                          delegated=False)
                return "backoff"
            try:
                self.tun.start(app_rules(rules))
            except Exception as e:
                self._egress_wait = type(e).__name__ == "EgressUnsafe"
                self._sig = None
                self._failed(str(e) or type(e).__name__)
                self._set(result="error", watcher=True, tun="stopped", apps=labels, host=True, nodes=nodes,
                          delegated=False)
                return "error"
            self._sig = sig
            self._owned = True
            self._waiting = True
            self._egress_wait = False
            self._net_wait = False
            self.log("TUN: " + "; ".join(f"{r.label} -> {r.ports}" for r in rules))
            self._set(result="started", watcher=True, tun="starting", msg="", error="", net_wait=False, apps=labels,
                      host=True, nodes=nodes, delegated=False)
        self.spawn(self._await_start)
        return "started"

    def _await_start(self) -> None:
        tun = self.tun
        try:
            st = tun.wait_started(WAIT_START_S)
            state, msg = str(st.state), str(getattr(st, "msg", "") or "")
        except Exception as e:
            state, msg = "stopped", str(e)
        with self._lock:
            self._waiting = False
            if tun is not self.tun:
                return
            if state == "running":
                self._fails, self._retry_at = 0, 0.0
                self._net_wait = False
                self._set(tun="running", msg=msg, error="", net_wait=False)
            else:
                self._sig = None                    # the next step (after the back-off) starts again
                self._failed(msg or "TUN не запустился")
                self._set(tun=state, msg=msg)

    def _failed(self, error: str) -> None:
        if is_net_error(error):                  # no network (sleep / reconnect): no back-off, wait for the network
            self._net_wait = True
            delay = INTERVAL
        else:
            self._net_wait = False
            delay = BACKOFF[min(self._fails, len(BACKOFF) - 1)]
            self._fails += 1
        self._retry_at = self.clock() + delay
        self.log(f"TUN: {error} - " + ("waiting for the network" if self._net_wait else f"retry in {int(delay)} s"))
        with self._lock:
            self.state.update(error=error, retry_at=self._retry_at, net_wait=self._net_wait)

    def _start_stopped(self, data: dict, nodes: list) -> None:
        by_sid = {str(n.get("sid") or ""): n for n in nodes}
        now = self.clock()
        for sid in apps_model.needed_sids(data):
            node = by_sid.get(sid)
            if not node or node.get("running") or node.get("transitioning") or node.get("reserved"):
                continue
            last = self._started_at.get(sid)
            if last is not None and now - last < START_GAP:
                continue
            try:
                port = int(node.get("port") or str(node.get("listen", "")).rsplit(":", 1)[-1])
            except (TypeError, ValueError):
                continue
            self._started_at[sid] = now
            try:
                self.host.node_start(port)
                self.log(f"NODE_START {sid} :{port}")
            except Exception as e:
                self.log(f"NODE_START {sid}: {e}")

    # ── the loop ──
    def wake(self) -> None:
        self._wake.set()

    def run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.step()
            except Exception as e:                  # one broken step never stops the Watcher
                self.log(f"step: {type(e).__name__}: {e}")
            if self._stop.is_set():
                break
            self._wake.wait(INTERVAL)
            self._wake.clear()

    def start(self) -> "Watcher":
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self.run_loop, daemon=True, name="apps-watcher")
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
