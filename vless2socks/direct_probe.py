"""The direct probe of the main node (System TUN, build/system_tun_brief.md "набор Главный узел - прямые").

Which VLESS proxies work DIRECTLY through the physical adapter (the network of the provider may cut VLESS-Reality
to foreign servers): a temporary xray (bin/xray-direct.exe, config_builder.ensure_direct_xray) with one local SOCKS
inbound per proxy on a free port and its outbound bound to the physical IP (sendThrough), then
https://www.google.com/generate_204 through every inbound in parallel, PROBE_TIMEOUT_S per proxy. The child
processes get an environment without *_PROXY; the request is plain Python (SOCKS5 + TLS by hand - no curl).

- probe_nodes(nodes, prober=...) - the pure entry: `prober(nodes, timeout) -> {sid: {"ok", "ms", "error"}}` is
  replaceable (the unit tests run no xray and no network);
- Controller - when to probe (first time, every PERIOD_S, the network changed: another physical IP / gateway, a
  request of the user), one run at a time in a background thread, the last results in
  runtime/system_tun_direct.json (no secrets: sids, ok, ms, short error texts);
- request_refresh() - "probe now" from any process (the Tk window of the chains mod, the web UI): a flag file the
  host picks up at its next tick.
Nothing here writes settings.json / instances.json: the caller puts the result into the direct set
(chains_model.apply_direct_probe)."""

from __future__ import annotations

import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

PROBE_HOST = "www.google.com"
PROBE_PATH = "/generate_204"
PROBE_TIMEOUT_S = 8.0
PERIOD_S = 1800.0                  # a re-probe every 30 min
RETRY_EMPTY_S = 300.0              # ... every 5 min while the last probe found nothing alive
NET_POLL_S = 30.0                  # how often the physical IP / gateway is looked at (a background thread)
NET_MIN_GAP_S = 5.0                # trigger model (19.11.2026): after a route change - looked at once after this
NET_BACKSTOP_S = NET_POLL_S        # ... and every NET_POLL_S anyway (the original poll period stays the backstop)
CHUNK = 32                         # proxies per temporary xray
MAX_PROCS = 4                      # temporary xray processes at once
WORKERS = 24                       # parallel requests per xray
START_WAIT_S = 6.0
STATE_NAME = "system_tun_direct.json"
REQUEST_NAME = "system_tun_direct.request"
NO_ADAPTER = "нет физического адаптера (сеть не подключена)"
NO_XRAY = "не найден xray (bin/xray-direct.exe)"

Prober = Callable[[list, float], dict]


def clean_env(env: Optional[dict] = None) -> dict:
    """The environment of a child process without *_PROXY (HTTP_PROXY, HTTPS_PROXY, ALL_PROXY, NO_PROXY, ...)."""
    src = os.environ if env is None else env
    return {k: v for k, v in src.items() if not k.lower().endswith("_proxy")}


def network_signature() -> tuple[str, str]:
    """(the IP of the physical adapter, its default gateway) now; ("", "") - no physical default route. Runs
    `route print` (cached NET_POLL_S): never call it on the UI thread."""
    try:
        from .bridge import parse_default_routes, physical_interface
        from .winroute import route_print_default
        out = route_print_default()
        ip = physical_interface(out) or ""
        if not ip:
            return "", ""
        gw = next((r.gateway for r in parse_default_routes(out)
                   if r.iface == ip and r.mask == "0.0.0.0" and r.gateway[:1].isdigit()), "")
        return ip, gw
    except Exception:
        return "", ""


# ── the temporary xray ──
def outbound_of(url: str, tag: str, send_through: str = "") -> dict:
    """The VLESS outbound of a proxy link bound to `send_through`. ValueError - not a VLESS link."""
    from .url import VlessServer, parse_proxy_url
    from .xray import config_builder
    try:
        server = parse_proxy_url(str(url or ""), strict=False)
    except Exception:
        raise ValueError("ссылка узла не разбирается") from None
    if not isinstance(server, VlessServer):
        raise ValueError("не VLESS")
    out = config_builder._vless_outbound(server)
    out["tag"] = tag
    if send_through:
        out["sendThrough"] = send_through
    return out


def build_config(items: list) -> dict:
    """One xray config for `items` = [(port, outbound)]: SOCKS inbound i<k> on 127.0.0.1:port -> outbound o<k>."""
    cfg: dict[str, Any] = {"log": {"loglevel": "none"}, "inbounds": [], "outbounds": [],
                           "routing": {"domainStrategy": "AsIs", "rules": []}}
    for k, (port, outbound) in enumerate(items):
        ob = dict(outbound, tag=f"o{k}")
        cfg["inbounds"].append({"tag": f"i{k}", "listen": "127.0.0.1", "port": int(port), "protocol": "socks",
                                "settings": {"auth": "noauth", "udp": False}})
        cfg["outbounds"].append(ob)
        cfg["routing"]["rules"].append({"type": "field", "inboundTag": [f"i{k}"], "outboundTag": f"o{k}"})
    cfg["outbounds"].append({"tag": "block", "protocol": "blackhole", "settings": {}})
    return cfg


def _free_ports(n: int) -> list[int]:
    socks, ports = [], []
    try:
        for _ in range(n):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            socks.append(s)
            ports.append(s.getsockname()[1])
    finally:
        for s in socks:
            s.close()
    return ports


def _recv_exact(sock, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        part = sock.recv(n - len(buf))
        if not part:
            raise OSError("соединение закрыто")
        buf += part
    return buf


def http_204_via_socks(port: int, timeout: float = PROBE_TIMEOUT_S, host: str = PROBE_HOST,
                       path: str = PROBE_PATH) -> tuple[bool, Optional[int], str]:
    """GET https://host/path through the SOCKS5 on 127.0.0.1:port (the name is resolved by the proxy): (answered
    204, ms, the error text). Never longer than `timeout`."""
    started = time.monotonic()
    deadline = started + float(timeout)

    def left() -> float:
        rest = deadline - time.monotonic()
        if rest <= 0:
            raise socket.timeout("таймаут")
        return rest

    sock = None
    try:
        sock = socket.create_connection(("127.0.0.1", int(port)), timeout=left())
        sock.settimeout(left())
        sock.sendall(b"\x05\x01\x00")
        if _recv_exact(sock, 2) != b"\x05\x00":
            return False, None, "socks: отказ"
        name = host.encode("idna")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + (443).to_bytes(2, "big"))
        sock.settimeout(left())
        head = _recv_exact(sock, 4)
        if head[1] != 0:
            return False, None, f"socks: код {head[1]}"
        _recv_exact(sock, {1: 4, 4: 16}.get(head[3]) or _recv_exact(sock, 1)[0])
        _recv_exact(sock, 2)
        sock.settimeout(left())
        tls = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        sock = tls
        tls.settimeout(left())
        tls.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: curl/8\r\nConnection: close\r\n\r\n"
                    .encode("ascii"))
        tls.settimeout(left())
        line = tls.recv(64).split(b"\r\n", 1)[0].decode("ascii", "replace")
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "204":
            return True, max(1, int(round((time.monotonic() - started) * 1000))), ""
        return False, None, f"ответ {parts[1] if len(parts) >= 2 else '?'}"
    except socket.timeout:
        return False, None, "таймаут"
    except ssl.SSLError as e:
        return False, None, f"TLS: {getattr(e, 'reason', '') or type(e).__name__}"
    except OSError as e:
        return False, None, str(e.strerror or e) or type(e).__name__
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


class XrayDirectProber:
    """The real prober: temporary xray processes (`xray` - by default bin/xray-direct.exe) bound to `send_through`
    (by default the physical IP now). Callable (nodes, timeout) -> {sid: {"ok", "ms", "error"}}; `nodes` -
    [{"sid", "url"}]."""

    def __init__(self, xray: Optional[Path] = None, send_through: Optional[str] = None, popen=subprocess.Popen,
                 request: Callable[..., tuple] = http_204_via_socks):
        self.xray = Path(xray) if xray else None
        self.send_through = send_through
        self._popen = popen
        self._request = request
        self._procs: list = []
        self._lock = threading.Lock()

    def _exe(self) -> Optional[Path]:
        if self.xray is None:
            from .xray import config_builder
            self.xray = config_builder.ensure_direct_xray()
        return self.xray if self.xray and Path(self.xray).exists() else None

    def __call__(self, nodes: list, timeout: float = PROBE_TIMEOUT_S) -> dict:
        out: dict[str, dict] = {}
        send = self.send_through if self.send_through is not None else network_signature()[0]
        exe = self._exe()
        why = NO_XRAY if exe is None else (NO_ADAPTER if not send else "")
        todo: list[tuple[str, dict]] = []
        for n in nodes or []:
            sid = str(n.get("sid") or "")
            if not sid:
                continue
            if why:
                out[sid] = {"ok": False, "ms": None, "error": why}
                continue
            try:
                todo.append((sid, outbound_of(str(n.get("url") or ""), "o", send)))
            except ValueError as e:
                out[sid] = {"ok": False, "ms": None, "error": str(e)}
        chunks = [todo[i:i + CHUNK] for i in range(0, len(todo), CHUNK)]
        try:
            if chunks:
                with ThreadPoolExecutor(max_workers=min(MAX_PROCS, len(chunks)),
                                        thread_name_prefix="direct-probe") as ex:
                    for part in ex.map(lambda c: self._chunk(exe, c, timeout), chunks):
                        out.update(part)
        finally:
            self.kill()
        return out

    def _chunk(self, exe: Path, chunk: list, timeout: float) -> dict:
        """Probe one group through one xray; xray refused the config (one bad link) - halves, down to one proxy."""
        ports = _free_ports(len(chunk))
        proc, path = self._start(exe, build_config([(p, ob) for p, (_sid, ob) in zip(ports, chunk)]), ports[0])
        try:
            if proc is None:
                if len(chunk) == 1:
                    return {chunk[0][0]: {"ok": False, "ms": None, "error": "xray не принял настройки узла"}}
                mid = len(chunk) // 2
                res = self._chunk(exe, chunk[:mid], timeout)
                res.update(self._chunk(exe, chunk[mid:], timeout))
                return res
            with ThreadPoolExecutor(max_workers=min(WORKERS, len(chunk)), thread_name_prefix="direct-req") as ex:
                got = list(ex.map(lambda p: self._request(p, timeout), ports))
            return {sid: {"ok": bool(ok), "ms": ms, "error": str(err or "")}
                    for (sid, _ob), (ok, ms, err) in zip(chunk, got)}
        finally:
            self._stop(proc)
            if path:
                try:
                    os.unlink(path)                    # it holds the keys of the proxies
                except OSError:
                    pass

    def _start(self, exe: Path, config: dict, port: int) -> tuple:
        from .noconsole import no_window_kwargs
        fd, path = tempfile.mkstemp(prefix="v2s-direct-probe-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(config, f)
        try:
            proc = self._popen([str(exe), "run", "-c", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               stdin=subprocess.DEVNULL, cwd=str(Path(exe).parent), env=clean_env(),
                               **no_window_kwargs())
        except OSError:
            return None, path
        with self._lock:
            self._procs.append(proc)
        deadline = time.monotonic() + START_WAIT_S
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return None, path
            try:
                with socket.create_connection(("127.0.0.1", int(port)), timeout=0.2):
                    return proc, path
            except OSError:
                time.sleep(0.1)
        self._stop(proc)
        return None, path

    def _stop(self, proc) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
                proc.wait(5)
        except Exception:
            pass
        with self._lock:
            if proc in self._procs:
                self._procs.remove(proc)

    def kill(self) -> None:
        """Every temporary xray still alive (the end of a run, an exception)."""
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            self._stop(p)


def probe_nodes(nodes: list, *, prober: Optional[Prober] = None, timeout: float = PROBE_TIMEOUT_S) -> dict:
    """Which of `nodes` ([{"sid", "url"}]) work directly: {sid: {"ok": bool, "ms": int | None, "error": str}} for
    every sid given (a prober that raised / skipped a proxy - "ok": False). `prober` - XrayDirectProber by default."""
    items = [n for n in nodes or [] if isinstance(n, dict) and str(n.get("sid") or "")]
    if not items:
        return {}
    try:
        got = (prober or XrayDirectProber())(items, float(timeout)) or {}
        err = "нет ответа пробы"
    except Exception as e:                           # noqa: BLE001 - a probe never breaks the caller
        got, err = {}, f"проба не удалась: {type(e).__name__}"
    out: dict[str, dict] = {}
    for n in items:
        sid = str(n["sid"])
        r = got.get(sid) if isinstance(got.get(sid), dict) else None
        if r is None:
            out[sid] = {"ok": False, "ms": None, "error": err}
        else:
            ms = r.get("ms")
            out[sid] = {"ok": r.get("ok") is True, "ms": int(ms) if isinstance(ms, (int, float)) and ms else None,
                        "error": str(r.get("error") or "")}
    return out


# ── the state file and the request flag ──
def runtime_dir() -> Path:
    from .paths import APP_DIR
    return Path(APP_DIR) / "runtime"


def state_path() -> Path:
    return runtime_dir() / STATE_NAME


def request_path() -> Path:
    return runtime_dir() / REQUEST_NAME


def load_state(path: Optional[Path] = None) -> dict:
    """The last probe: {"at" (epoch s), "reason", "net": [ip, gateway], "results": {sid: {"ok", "ms", "error",
    "at"}}, "asked", "alive", "error"}; {} - never probed."""
    try:
        with open(path or state_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict, path: Optional[Path] = None) -> None:
    p = Path(path or state_path())
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def request_refresh(path: Optional[Path] = None) -> bool:
    """Ask the host to probe now (any process): the flag file the host's tick consumes. False - not written."""
    p = Path(path or request_path())
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(time.time()), encoding="utf-8")
        return True
    except OSError:
        return False


class Controller:
    """When to probe and one run at a time. The host calls poll_network() and due() at every tick (both cheap, no
    blocking) and start() when due() names a reason; the result comes to `done(result)` in the probe thread."""

    def __init__(self, prober: Optional[Prober] = None, path: Optional[Path] = None,
                 request: Optional[Path] = None, clock: Callable[[], float] = time.time,
                 network: Callable[[], tuple] = network_signature, period: float = PERIOD_S,
                 retry_empty: float = RETRY_EMPTY_S, timeout: float = PROBE_TIMEOUT_S):
        self.prober = prober
        self.path = path
        self.request = request
        self.clock = clock
        self.network = network
        self.period = float(period)
        self.retry_empty = float(retry_empty)
        self.timeout = float(timeout)
        self.running = False
        self.reason = ""
        self.started = 0.0
        self.net: Optional[tuple] = None          # the last (ip, gateway) seen; None - not looked at yet
        self._net_at = -1e9
        self._net_busy = False
        self._manual = False
        self._lock = threading.Lock()
        self._state: Optional[dict] = None

    # the state
    def state(self) -> dict:
        """The last probe (load_state) + "running", "reason" of the run in progress, "started", "next" (epoch s of
        the next periodic probe, None - never probed)."""
        with self._lock:
            if self._state is None:
                self._state = load_state(self.path)
            st = dict(self._state)
        at = st.get("at") if isinstance(st.get("at"), (int, float)) else None
        st.update(running=self.running, run_reason=self.reason if self.running else "",
                  started=self.started if self.running else None,
                  next=(at + self._gap(st)) if at is not None else None)
        return st

    def _gap(self, st: dict) -> float:
        return self.retry_empty if st.get("asked") and not st.get("alive") else self.period

    def _route_watch(self) -> bool:
        """The route-change thread runs (started on the first call); False - not available (poll instead)."""
        if getattr(self, "_rw_state", None) is None:
            self._rw_state = "off"
            if sys.platform == "win32" and self.network is network_signature:
                try:
                    import ctypes
                    fn = ctypes.windll.iphlpapi.NotifyRouteChange
                    fn.argtypes, fn.restype = [ctypes.c_void_p, ctypes.c_void_p], ctypes.c_ulong
                except Exception:                    # noqa: BLE001
                    return False
                self._rw_state = "on"

                def look() -> None:
                    try:
                        self.net = tuple(self.network())
                    except Exception:                # noqa: BLE001
                        pass
                    self._net_at = time.monotonic()

                def changed() -> None:
                    while True:
                        try:
                            rc = fn(None, None)      # blocks until a route of this machine changes
                        except Exception:            # noqa: BLE001
                            rc = -1
                        if rc != 0:
                            self._rw_state = "off"   # back to polling
                            return
                        time.sleep(NET_MIN_GAP_S)    # a burst of route changes (an adapter up): looked at once
                        look()

                def backstop() -> None:
                    while self._rw_state == "on":
                        look()
                        time.sleep(NET_BACKSTOP_S)
                threading.Thread(target=changed, daemon=True, name="system-tun-route-change").start()
                threading.Thread(target=backstop, daemon=True, name="system-tun-net").start()
        return self._rw_state == "on"

    # the triggers
    def ask(self) -> None:
        """A request of the user in this process: probe at the next tick."""
        self._manual = True

    def _take_request(self) -> bool:
        p = Path(self.request or request_path())
        try:
            if p.exists():
                p.unlink()
                return True
        except OSError:
            pass
        return False

    def poll_network(self) -> None:
        """Look at the physical IP / gateway in a background thread. 19.11.2026 (CPU, trigger model): on Windows a
        daemon thread blocks in iphlpapi NotifyRouteChange and runs `route print` only after a route change (at most
        every NET_MIN_GAP_S, plus a backstop every NET_BACKSTOP_S); elsewhere / when that fails - every NET_POLL_S
        as before."""
        if self._route_watch():
            return
        now = time.monotonic()
        if self._net_busy or now - self._net_at < NET_POLL_S:
            return
        self._net_busy, self._net_at = True, now

        def work() -> None:
            try:
                self.net = tuple(self.network())
            except Exception:
                pass
            finally:
                self._net_busy = False
        threading.Thread(target=work, daemon=True, name="system-tun-net").start()

    def due(self) -> str:
        """Why a probe must start now: "manual" (ask / request_refresh), "first" (never probed), "network" (another
        physical IP or gateway than at the last probe), "period" (PERIOD_S passed; RETRY_EMPTY_S while nothing was
        alive); "" - not now (also while one runs)."""
        if self.running:
            return ""
        if self._take_request() or self._manual:
            self._manual = True
            return "manual"
        st = self.state()
        at = st.get("at") if isinstance(st.get("at"), (int, float)) else None
        if at is None:
            return "first"
        net = self.net
        if net is not None and net[0] and list(net) != list(st.get("net") or []):
            return "network"
        if self.clock() - at >= self._gap(st):
            return "period"
        return ""

    # the run
    def run(self, nodes: list, reason: str = "manual") -> dict:
        """Probe now in THIS thread: the result = the new state ({"at", "reason", "net", "results", "asked",
        "alive", "error"}), stored in the state file."""
        if not self._claim(reason):
            return {}
        return self._run(nodes, reason)

    def _claim(self, reason: str) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running, self.reason, self.started = True, str(reason), self.clock()
            self._manual = False
            return True

    def _run(self, nodes: list, reason: str) -> dict:
        try:
            try:
                net = tuple(self.network())
                self.net = net
            except Exception:
                net = self.net or ("", "")
            now = self.clock()
            res = probe_nodes(nodes, prober=self.prober, timeout=self.timeout)
            for r in res.values():
                r["at"] = now
            alive = sum(1 for r in res.values() if r["ok"])
            error = ""
            if res and not alive:
                errs = {r["error"] for r in res.values()}
                error = errs.pop() if len(errs) == 1 and errs & {NO_ADAPTER, NO_XRAY} else ""
            state = {"at": now, "reason": str(reason), "net": list(net), "results": res, "asked": len(res),
                     "alive": alive, "error": error}
            with self._lock:
                self._state = state
            save_state(state, self.path)
            return dict(state)
        finally:
            self.running = False

    def start(self, nodes: list, reason: str, done: Optional[Callable[[dict], None]] = None) -> bool:
        """run() in a background thread; `done(state)` there when it ends. False - one is running already."""
        if not self._claim(reason):
            return False

        def work() -> None:
            state = self._run(nodes, reason)
            if done is not None and state:
                try:
                    done(state)
                except Exception:                    # noqa: BLE001
                    pass
        threading.Thread(target=work, daemon=True, name="system-tun-probe").start()
        return True


_controller: Optional[Controller] = None
_controller_lock = threading.Lock()


def controller() -> Controller:
    """The one Controller of this process (the host)."""
    global _controller
    with _controller_lock:
        if _controller is None:
            _controller = Controller()
        return _controller
