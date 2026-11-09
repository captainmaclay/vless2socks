"""Private AmneziaWG copies of a chain (MODS_CONTRACT.md "Fastest favorites with reserved exits").

A reserved hop 2..N of a chain (hop "reserve") holds WireGuard / AmneziaWG proxies whose nodes the host stops
(NODE_RESERVE): one key = one session, so only the chain uses them. xray does not speak AmneziaWG - every AmneziaWG
proxy of such a hop (the current one and every auto-pick candidate) runs in its OWN mihomo of the chain:
`amneziawg.build_mihomo_config(server, port, via="127.0.0.1:<bridge port of the chain>")` - SOCKS5 (TCP + UDP) on
a free local "virtual" port; mihomo reaches its server through the hops before the reserved one (the chain's
`bridge-in` -> hop k-1). The chain's xray uses that port as "socket:<port>".

Files: <runtime>/mods/chains/<chain id>/awg-<hop>-<n>/ - config.yaml (holds the key: removed as soon as mihomo has
read it, and on stop), pid (chain_runtime.kill_orphans kills a mihomo left by a past run). The processes live while
the chain process lives: stopped with it, restarted with it (their WireGuard session goes through the chain's xray).
Never logs the URL or the key; errors are masked.
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from .noconsole import no_window_kwargs
from .url import AmneziaWGServer, ConfigError, parse_proxy_url

__all__ = ["PrivateAWG", "PrivateAWGError", "parse_awg", "free_port", "START_TIMEOUT_S", "PRIVATE_PREFIX"]

START_TIMEOUT_S = 15.0
STOP_TIMEOUT_S = 3.0
PRIVATE_PREFIX = "awg-"                 # == chain_runtime.PRIVATE_PREFIX
CONFIG_NAME = "config.yaml"
PID_NAME = "pid"
LOG_NAME = "mihomo.log"


class PrivateAWGError(RuntimeError):
    """A private AmneziaWG copy did not start; the message (Russian) holds no secrets."""


def parse_awg(url: str) -> AmneziaWGServer:
    try:
        server = parse_proxy_url(url, strict=False)
    except (ConfigError, ValueError, OSError):
        raise PrivateAWGError("AmneziaWG: ссылка прокси не разбирается") from None
    if not isinstance(server, AmneziaWGServer):
        raise PrivateAWGError("не AmneziaWG")
    return server


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _port_open(port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


class PrivateAWG:
    """One private mihomo with one AmneziaWG proxy of a reserved hop: `start(url, via_port)` -> its SOCKS5 port."""

    def __init__(self, chain_dir: Path, name: str, exe: Optional[Path] = None, popen=subprocess.Popen,
                 port_open: Callable[[int], bool] = _port_open, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.dir = Path(chain_dir) / f"{PRIVATE_PREFIX}{name}"
        self.exe = Path(exe) if exe else None
        self._popen = popen
        self._port_open = port_open
        self._clock = clock
        self._sleep = sleep
        self._proc = None
        self.port = 0
        self.pid: Optional[int] = None

    def _exe(self) -> Path:
        if self.exe is None:
            from .amneziawg import AmneziaWGError, ensure_mihomo
            try:
                self.exe = ensure_mihomo()
            except AmneziaWGError as e:
                raise PrivateAWGError(f"AmneziaWG: нет mihomo ({str(e)[:120]})") from None
        return self.exe

    def launch(self, url: str, via_port: int, port: int = 0) -> int:
        """Start mihomo (no wait): the config goes to <dir>/config.yaml, the pid to <dir>/pid. Returns the port."""
        from .amneziawg import build_mihomo_config
        self.stop()
        server = parse_awg(url)
        exe = self._exe()
        self.port = int(port or free_port())
        self.dir.mkdir(parents=True, exist_ok=True)
        cfg = build_mihomo_config(server, self.port, via=f"127.0.0.1:{int(via_port)}")
        cfg["log-level"] = "warning"
        (self.dir / CONFIG_NAME).write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            with open(self.dir / LOG_NAME, "wb") as log:
                self._proc = self._popen([str(exe), "-d", str(self.dir), "-f", str(self.dir / CONFIG_NAME)],
                                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                         cwd=str(self.dir), **no_window_kwargs())
        except OSError as err:
            self._proc = None
            _unlink(self.dir / CONFIG_NAME)
            raise PrivateAWGError(f"mihomo не запустился: {err.strerror or err}") from None
        self.pid = getattr(self._proc, "pid", None)
        try:
            (self.dir / PID_NAME).write_text(str(self.pid or ""), encoding="utf-8")
        except OSError:
            pass
        return self.port

    def wait(self, timeout: float = START_TIMEOUT_S) -> None:
        """Until its SOCKS5 port opens; then the config with the key is removed. PrivateAWGError - it did not."""
        deadline = self._clock() + timeout
        while self._proc is not None:
            if self._proc.poll() is not None:
                break
            if self._port_open(self.port):
                _unlink(self.dir / CONFIG_NAME)
                return
            if self._clock() >= deadline:
                break
            self._sleep(0.1)
        exited = self._proc is None or self._proc.poll() is not None
        self.stop()
        raise PrivateAWGError("mihomo AmneziaWG завершился" if exited
                              else f"mihomo AmneziaWG не открыл порт за {timeout:g} с")

    def start(self, url: str, via_port: int, port: int = 0, timeout: float = START_TIMEOUT_S) -> int:
        self.launch(url, via_port, port)
        self.wait(timeout)
        return self.port

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(STOP_TIMEOUT_S)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(STOP_TIMEOUT_S)
            except Exception:
                pass
        self.pid = None
        shutil.rmtree(self.dir, ignore_errors=True)     # pid, config with the key, mihomo cache

    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None
