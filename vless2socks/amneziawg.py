"""AmneziaWG как источник трафика для локального SOCKS5.

xray протокол AmneziaWG (WireGuard с обфускацией Jc/S1/H1...) не знает. Поэтому
туннель держит mihomo (Clash.Meta): его WireGuard-прокси с amnezia-wg-option
понимает AmneziaWG 1.0-3.1 и работает в userspace, без драйвера и без прав
администратора. mihomo слушает SOCKS5 на свободном порту 127.0.0.1 — с UDP
(голос, игры, QUIC); xray, как и для остальных протоколов, слушает порт
пользователя (SOCKS5 + HTTP, killswitch, split tunnel) и ходит в этот
внутренний порт socks-outbound'ом.

Раньше здесь был wireproxy-awg, но его SOCKS5 UDP не умеет — голос Discord и
прочий UDP через такой профиль не шёл.

Жизненный цикл как у OpenVPN (openvpn.py): main.py поднимает туннель до xray,
следит за ним и гасит после. Процесс дочерний к main.py, так что taskkill /T из
GUI убирает его вместе с прокси.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import os
import shutil
import socket
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

from .logging_setup import get_logger
from .noconsole import no_window_kwargs
from .paths import APP_DIR

log = get_logger("amneziawg")

__all__ = ["AmneziaWGError", "AmneziaWGTunnel", "build_mihomo_config", "find_mihomo", "ensure_mihomo", "EXE"]

EXE = "mihomo.exe" if sys.platform == "win32" else "mihomo"
START_TIMEOUT = 20.0
PROXY_NAME = "awg"

#: Параметры AWG 3.x: при них mihomo нужна реализация version 3, остальное - legacy (1.0 / 1.5 / 2.0).
_AWG3_KEYS = {"HeaderProtectionKey", "ContentPaddingAddition", "RekeyAfterTime", "RekeyTimeout",
              "RejectAfterTime", "KeepaliveTimeout", "MaxHandshakeAttempts", "RandomTrailers", "DisableCookies"}
#: Имена ключей awg-quick -> mihomo amnezia-wg-option
_MIHOMO_KEYS = {
    "HeaderProtectionKey": "header-protection-key", "ContentPaddingAddition": "content-padding-addition",
    "RekeyAfterTime": "rekey-after-time", "RekeyTimeout": "rekey-timeout", "RejectAfterTime": "reject-after-time",
    "KeepaliveTimeout": "keepalive-timeout", "MaxHandshakeAttempts": "max-handshake-attempts",
    "RandomTrailers": "random-trailers", "DisableCookies": "disable-cookies",
}
_BOOL_KEYS = {"RandomTrailers", "DisableCookies"}
_TEXT_KEYS = {"I1", "I2", "I3", "I4", "I5", "HeaderProtectionKey"}


class AmneziaWGError(RuntimeError):
    """Туннель не поднялся или упал; текст — для пользователя."""


# ── бинарник ────────────────────────────────────────────────

def search_paths() -> list[Path]:
    """Где ищется mihomo — в порядке приоритета."""
    candidates = [APP_DIR / "bin" / EXE, APP_DIR / EXE, Path.cwd() / "bin" / EXE]
    env = os.environ.get("MIHOMO_PATH")
    if env:
        candidates.insert(0, Path(env))
    return candidates


def find_mihomo(explicit: str = "") -> Optional[Path]:
    """Путь к mihomo: явный, bin/ рядом с программой, PATH."""
    for c in ([Path(explicit)] if explicit else []) + search_paths():
        if c.is_file():
            return c.resolve()
    found = shutil.which("mihomo")
    return Path(found) if found else None


def ensure_mihomo() -> Path:
    """Найти mihomo, а если его нет — скачать в bin/ (как GUI докачивает xray)."""
    exe = find_mihomo()
    if exe:
        return exe
    log.info("mihomo не найден — скачиваю в %s", APP_DIR / "bin")
    try:
        from tools.get_mihomo import install
        from tools.get_xray import DownloadError
    except ImportError as exc:  # сборка без tools/
        raise AmneziaWGError(f"mihomo не найден, загрузчик недоступен: {exc}") from None
    try:
        return install(None, APP_DIR / "bin")
    except (DownloadError, OSError, ValueError) as exc:
        raise AmneziaWGError(
            f"не удалось скачать mihomo: {exc}\n"
            f"Скачайте вручную: https://github.com/MetaCubeX/mihomo/releases "
            f"и положите mihomo.exe в {APP_DIR / 'bin'}"
        ) from None


# ── конфиг ──────────────────────────────────────────────────

def _num_or_text(value: str) -> Any:
    v = str(value).strip()
    return int(v) if v.isdigit() else v


def amnezia_option(awg: dict[str, str]) -> dict[str, Any]:
    """Параметры awg-quick (Jc, S1, H1-H4, I1-I5, ключи 3.x) -> amnezia-wg-option mihomo."""
    opt: dict[str, Any] = {}
    for key, value in awg.items():
        name = _MIHOMO_KEYS.get(key, key.lower())
        if key in _BOOL_KEYS:
            opt[name] = str(value).strip().lower() in ("1", "on", "true", "yes")
        elif key in _TEXT_KEYS:
            opt[name] = str(value)
        else:
            opt[name] = _num_or_text(value)  # число или диапазон "15-25"
    if _AWG3_KEYS & set(awg):
        opt["version"] = 3
    return opt


BRIDGE_PROXY_NAME = "bridge-hop"


def build_mihomo_config(server, socks_port: int, *, host: str = "127.0.0.1", via: str = "") -> dict[str, Any]:
    """Конфиг mihomo: один WireGuard/AmneziaWG-прокси, SOCKS5 (TCP+UDP) на socks_port, всё в него.

    via = "127.0.0.1:<порт>" (bridgeVia: мост On-Bridge или порт моста цепочки, узел-звено): к своему серверу
    AmneziaWG подключается через этот локальный SOCKS5 (dialer-proxy, UDP через UDP ASSOCIATE), а не напрямую.

    YAML - надмножество JSON, поэтому пишем JSON: без зависимостей и без экранирования.
    """
    proxy: dict[str, Any] = {
        "name": PROXY_NAME,
        "type": "wireguard",
        "server": server.address,
        "port": int(server.port),
        "private-key": server.secret_key,
        "public-key": server.peer_public_key,
        "udp": True,
        "mtu": int(server.mtu or 1420),
        "allowed-ips": list(server.allowed_ips or ["0.0.0.0/0", "::/0"]),
    }
    for addr in server.local_address:
        try:
            ip = ipaddress.ip_interface(addr.strip()).ip
        except ValueError:
            continue
        key = "ipv6" if ip.version == 6 else "ip"
        proxy.setdefault(key, str(ip))
    if server.preshared_key:
        proxy["pre-shared-key"] = server.preshared_key
    if server.keep_alive:
        proxy["persistent-keepalive"] = int(server.keep_alive)
    if server.reserved:
        proxy["reserved"] = list(server.reserved)
    if server.dns:
        # Имена из SOCKS5-запросов разрешаются внутри туннеля, DNS профиля - как у клиента Amnezia.
        proxy["remote-dns-resolve"] = True
        proxy["dns"] = list(server.dns)
    awg = getattr(server, "awg", None) or {}
    if awg:
        proxy["amnezia-wg-option"] = amnezia_option(awg)
    proxies = [proxy]
    via = str(via or "").strip()
    if via:
        v_host, _, v_port = via.rpartition(":")
        proxy["dialer-proxy"] = BRIDGE_PROXY_NAME
        proxies.append({"name": BRIDGE_PROXY_NAME, "type": "socks5", "server": v_host or "127.0.0.1",
                        "port": int(v_port), "udp": True})

    return {
        "socks-port": int(socks_port),
        "bind-address": host,
        "allow-lan": False,
        "ipv6": True,
        "mode": "rule",
        "log-level": "info",
        "geo-auto-update": False,
        "profile": {"store-selected": False, "store-fake-ip": False},
        "proxies": proxies,
        "rules": [f"MATCH,{PROXY_NAME}"],
    }


def _free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


# ── туннель ─────────────────────────────────────────────────

class AmneziaWGTunnel:
    """Процесс mihomo с AmneziaWG и SOCKS5 (TCP+UDP) на свободном локальном порту."""

    def __init__(self, server, *, runtime_dir: Path | None = None, exe: str = "", timeout: float = START_TIMEOUT,
                 via: str = ""):
        self.server = server
        self.via = str(via or "").strip()
        self.runtime_dir = Path(runtime_dir or (APP_DIR / "runtime"))
        self.exe = exe
        self.timeout = timeout
        self.host = "127.0.0.1"
        self.port = 0
        self.config_path: Optional[Path] = None
        self.work_dir: Optional[Path] = None
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._reader: Optional[asyncio.Task] = None
        self._tail: deque[str] = deque(maxlen=40)

    async def start(self) -> int:
        """Запустить mihomo и дождаться его SOCKS5. Возвращает порт."""
        exe = Path(self.exe) if self.exe else await asyncio.get_running_loop().run_in_executor(None, ensure_mihomo)
        self.port = _free_port(self.host)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self._sweep_stale_configs()
        # Своя папка на каждый процесс: mihomo держит в ней cache.db под блокировкой
        self.work_dir = self.runtime_dir / f"mihomo-awg-{os.getpid()}"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.runtime_dir / f"amneziawg-{os.getpid()}-{self.port}.yaml"
        data = build_mihomo_config(self.server, self.port, host=self.host, via=self.via)
        self.config_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info("AmneziaWG: %s:%s через %s, SOCKS5 %s:%d (TCP+UDP)%s",
                 self.server.address, self.server.port, exe.name, self.host, self.port,
                 f", к серверу через мост {self.via}" if self.via else "")
        try:
            self._proc = await asyncio.create_subprocess_exec(
                str(exe), "-d", str(self.work_dir), "-f", str(self.config_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
                cwd=str(self.work_dir),
                **no_window_kwargs(),
            )
        except OSError as exc:
            self._cleanup_config()
            raise AmneziaWGError(f"не удалось запустить {exe}: {exc}") from None
        self._reader = asyncio.ensure_future(self._pump())

        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if self._proc.returncode is not None:
                await asyncio.sleep(0.2)  # дочитать последние строки лога
                code = self._proc.returncode
                await self.stop()
                raise AmneziaWGError(f"mihomo завершился (код {code}): {self._diagnose()}")
            if await _port_accepts(self.host, self.port):
                # Конфиг прочитан: файл с закрытым ключом больше не нужен, а taskkill /F из GUI
                # не дал бы удалить его в stop().
                self._cleanup_config()
                self.server.local_socks_port = self.port
                return self.port
            await asyncio.sleep(0.2)
        await self.stop()
        raise AmneziaWGError(f"mihomo не открыл SOCKS5 за {self.timeout:.0f} с: {self._diagnose()}")

    def done(self) -> bool:
        return self._proc is not None and self._proc.returncode is not None

    def log_tail(self) -> list[str]:
        return list(self._tail)

    async def stop(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
            self._reader = None
        self._cleanup_config()
        if self.work_dir is not None:
            shutil.rmtree(self.work_dir, ignore_errors=True)

    def _cleanup_config(self) -> None:
        # В файле закрытый ключ: на диске он нужен только пока процесс его читает.
        if self.config_path is not None:
            with contextlib.suppress(OSError):
                self.config_path.unlink()

    def _sweep_stale_configs(self) -> None:
        """Убрать конфиги, оставшиеся от прокси, убитого до того, как mihomo их прочитал."""
        for pattern in ("amneziawg-*.yaml", "amneziawg-*.conf"):
            for old in self.runtime_dir.glob(pattern):
                with contextlib.suppress(OSError):
                    if time.time() - old.stat().st_mtime > 2 * self.timeout:
                        old.unlink()
        # Папки прокси, убитых taskkill /F (stop() не успел их убрать)
        for old in self.runtime_dir.glob("mihomo-awg-*"):
            with contextlib.suppress(OSError):
                if old.is_dir() and time.time() - old.stat().st_mtime > 86400:
                    shutil.rmtree(old, ignore_errors=True)

    async def _pump(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                raw = await self._proc.stdout.readline()
                if not raw:
                    return
                line = raw.decode("utf-8", "replace").rstrip()
                if not line:
                    continue
                self._tail.append(line)
                if "level=debug" in line:
                    log.debug("awg: %s", line)
                elif "level=warning" in line or "level=error" in line or "level=fatal" in line:
                    log.warning("awg: %s", line)
                else:
                    log.info("awg: %s", line)
        except (asyncio.CancelledError, ConnectionError):
            return

    def _diagnose(self) -> str:
        lines = [ln for ln in self._tail if ln.strip()]
        bad = [ln for ln in lines if "level=error" in ln or "level=fatal" in ln]
        return (bad or lines or ["нет вывода"])[-1]


async def _port_accepts(host: str, port: int) -> bool:
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1.0)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return True
