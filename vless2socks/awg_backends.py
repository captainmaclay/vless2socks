"""Подключаемые движки AmneziaWG: mihomo, xray-native и awg-wireproxy (amneziawg-go).

Единый интерфейс :class:`AwgBackend` и выбор/откат между реализациями:
  * ``mihomo`` — основной движок (полный AmneziaWG 1.0–3.1, мост via, interface-name, UDP).
  * ``xray-native`` — нативный wireguard outbound в xray-core (``noKernelTun: true`` +
    ``finalmask.udp`` noise) без лишнего процесса mihomo для совместимых профилей
    (например Proton FREE с ``S*=0, H=1..4``).
  * ``awg-wireproxy`` — эталонная библиотека ``amneziawg-go`` v3.1 (``bropines/awg-wireproxy``),
    прямое подключение без ``via`` и без ``interface-name`` (опциональный бинарник).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import shutil
import socket
import sys
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

from . import amneziawg
from .amneziawg import (
    DEFAULT_AWG_KEEPALIVE,
    DEFAULT_AWG_MTU,
    STALE_DIR_TTL_S,
    START_TIMEOUT,
    AmneziaWGError,
    AmneziaWGTunnel,
    _effective_keepalive,
    _effective_mtu,
    _filter_dns,
    _free_port,
    _port_accepts,
)
from .logging_setup import get_logger
from .noconsole import no_window_kwargs
from .paths import APP_DIR
from .url import AmneziaWGServer, is_xray_wg_compatible

log = get_logger("awg_backends")

ENGINES: tuple[str, ...] = ("auto", "mihomo", "xray-native", "awg-wireproxy")
CONCRETE_ENGINES: tuple[str, ...] = ("mihomo", "xray-native", "awg-wireproxy")
DEFAULT_ENGINE = "auto"

WIREPROXY_EXE = "awg-wireproxy.exe" if sys.platform == "win32" else "awg-wireproxy"
_XRAY_EXE = "xray.exe" if sys.platform == "win32" else "xray"
_OFF_BIND_VALUES = frozenset({"off", "none", "0", "false", "no"})
_AUTO_BIND_VALUES = frozenset({"auto-physical", "auto", "physical"})

__all__ = [
    "ENGINES",
    "CONCRETE_ENGINES",
    "DEFAULT_ENGINE",
    "DEFAULT_AWG_MTU",
    "DEFAULT_AWG_KEEPALIVE",
    "WIREPROXY_EXE",
    "BackendInfo",
    "AwgBackend",
    "MihomoBackend",
    "AwgWireproxyBackend",
    "XrayNativeBackend",
    "find_awg_wireproxy",
    "available_backends",
    "engine_supports",
    "fallback_order",
    "build_wireproxy_config",
    "create_backend",
]


@dataclass(frozen=True)
class BackendInfo:
    """Описание конкретного движка AmneziaWG и его возможностей."""

    id: str
    label: str
    library: str
    installed: bool
    path: Optional[str]
    supports_via: bool
    supports_bind: bool
    supports_awg_full: bool
    note: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ── поиск бинарников ────────────────────────────────────────


def find_awg_wireproxy(base_dir: str | Path | None = None, explicit: str = "") -> Optional[Path]:
    """Найти бинарник ``awg-wireproxy``: явный путь, ``bin/``, корень, PATH."""
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file():
            return p.resolve()
        return None

    if base_dir is not None:
        root = Path(base_dir)
        for cand in (root / "bin" / WIREPROXY_EXE, root / WIREPROXY_EXE):
            if cand.is_file():
                return cand.resolve()
        return None

    candidates: list[Path] = [
        APP_DIR / "bin" / WIREPROXY_EXE,
        APP_DIR / WIREPROXY_EXE,
        Path.cwd() / "bin" / WIREPROXY_EXE,
    ]
    env = os.environ.get("AWG_WIREPROXY_PATH")
    if env:
        candidates.insert(0, Path(env))
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    found = shutil.which("awg-wireproxy")
    return Path(found).resolve() if found else None


def _find_mihomo_in(base_dir: str | Path | None = None) -> Optional[Path]:
    if base_dir is not None:
        root = Path(base_dir)
        for cand in (root / "bin" / amneziawg.EXE, root / amneziawg.EXE):
            if cand.is_file():
                return cand.resolve()
        return None
    return amneziawg.find_mihomo()


def _find_xray_in(base_dir: str | Path | None = None) -> Optional[Path]:
    if base_dir is not None:
        root = Path(base_dir)
        for cand in (root / "bin" / _XRAY_EXE, root / _XRAY_EXE):
            if cand.is_file():
                return cand.resolve()
        return None
    try:
        from .xray.binary import XrayNotFound, find_xray
        return find_xray()
    except XrayNotFound:
        return None


# ── возможности и выбор ─────────────────────────────────────


def available_backends(base_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Список всех конкретных движков AWG с их статусом установки и возможностями."""
    mihomo_path = _find_mihomo_in(base_dir)
    xray_path = _find_xray_in(base_dir)
    wp_path = find_awg_wireproxy(base_dir=base_dir)

    infos = [
        BackendInfo(
            id="mihomo",
            label="Mihomo (Clash.Meta)",
            library="MetaCubeX/mihomo (wireguard-go + amnezia-wg-option)",
            installed=mihomo_path is not None,
            path=str(mihomo_path) if mihomo_path else None,
            supports_via=True,
            supports_bind=True,
            supports_awg_full=True,
            note="Основной движок: полный AmneziaWG 1.0–3.1, мост (via), привязка к интерфейсу, UDP.",
        ),
        BackendInfo(
            id="xray-native",
            label="Xray Native WireGuard",
            library="XTLS/Xray-core (wireguard noKernelTun + finalmask)",
            installed=xray_path is not None,
            path=str(xray_path) if xray_path else None,
            supports_via=True,
            supports_bind=False,
            supports_awg_full=False,
            note="Без лишнего процесса mihomo: для WG и AWG без S1..S4, нестандартных H1..H4 и I1..I5 (обход TUN через sendThrough=auto, без привязки по имени адаптера).",
        ),
        BackendInfo(
            id="awg-wireproxy",
            label="awg-wireproxy (amneziawg-go)",
            library="bropines/awg-wireproxy (amneziawg-go v3.1)",
            installed=wp_path is not None,
            path=str(wp_path) if wp_path else None,
            supports_via=False,
            supports_bind=False,
            supports_awg_full=True,
            note="Эталонная библиотека amneziawg-go (~12 МБ): только прямое подключение без via и interface-name.",
        ),
    ]
    return [info.to_dict() for info in infos]


def _has_active_bind(bind_interface: str | None) -> bool:
    val = str(bind_interface or "").strip()
    return bool(val) and val.lower() not in _OFF_BIND_VALUES


def engine_supports(
    engine: str,
    server: AmneziaWGServer,
    *,
    via: str = "",
    bind_interface: str = "",
    base_dir: str | Path | None = None,
) -> tuple[bool, str]:
    """Проверить, установлен ли движок и поддерживает ли он заданный профиль и режим маршрутизации."""
    eng = str(engine or "").strip().lower()
    if eng not in CONCRETE_ENGINES:
        return False, f"неизвестный движок AmneziaWG: {engine!r}"

    backends = {b["id"]: b for b in available_backends(base_dir=base_dir)}
    info = backends.get(eng)
    if not info or not info["installed"]:
        hints = {
            "mihomo": "python tools/get_mihomo.py",
            "xray-native": "python tools/get_xray.py",
            "awg-wireproxy": "python tools/get_awg_wireproxy.py",
        }
        return False, f"движок {eng} не установлен (скачать: {hints.get(eng, '')})"

    via_clean = str(via or "").strip()
    bind_active = _has_active_bind(bind_interface)

    if eng == "xray-native":
        if not is_xray_wg_compatible(server):
            return (
                False,
                "xray-native не поддерживает параметры обфускации AmneziaWG "
                "(ненулевые S1..S4, нестандартные H1..H4, I1..I5 или AWG 3.x)",
            )
        if bind_active and str(bind_interface or "").strip().lower() not in _AUTO_BIND_VALUES:
            return (
                False,
                "xray-native не поддерживает привязку к интерфейсу по имени адаптера "
                "(обход System TUN выполняется через sendThrough=auto)",
            )
        return True, ""

    if eng == "awg-wireproxy":
        if via_clean:
            return False, "awg-wireproxy не поддерживает подключение через мост (via)"
        if bind_active:
            return False, "awg-wireproxy не поддерживает привязку к сетевому интерфейсу (interface-name)"
        return True, ""

    return True, ""


def fallback_order(
    preferred: str,
    server: AmneziaWGServer,
    *,
    via: str = "",
    bind_interface: str = "",
    base_dir: str | Path | None = None,
) -> list[str]:
    """Порядок перебора движков для запуска профиля AmneziaWG.

    - При явном выборе конкретного движка (``mihomo`` / ``xray-native`` / ``awg-wireproxy``):
      возвращает ``[preferred]`` если движок подходит, иначе бросает :class:`AmneziaWGError`
      (без молчаливого переключения на другой движок).
    - При ``preferred == "auto"`` (или пусто): возвращает все установленные и подходящие
      движки в порядке приоритета: ``mihomo`` -> ``xray-native`` -> ``awg-wireproxy``.
    """
    pref = str(preferred or "").strip().lower() or DEFAULT_ENGINE
    if pref == "auto":
        order: list[str] = []
        for eng in CONCRETE_ENGINES:
            ok, _reason = engine_supports(
                eng, server, via=via, bind_interface=bind_interface, base_dir=base_dir,
            )
            if ok:
                order.append(eng)
        return order

    if pref not in CONCRETE_ENGINES:
        raise AmneziaWGError(f"неизвестный движок AmneziaWG: {preferred!r}")

    ok, reason = engine_supports(
        pref, server, via=via, bind_interface=bind_interface, base_dir=base_dir,
    )
    if not ok:
        raise AmneziaWGError(f"движок {pref} недоступен: {reason}")
    return [pref]


# ── конфиг awg-wireproxy ────────────────────────────────────


def _sanitize_ini_value(value: Any, field: str = "") -> str:
    """Отклонить управляющие переводы строк/NUL в значениях INI (защита от инъекции директив)."""
    text = str(value if value is not None else "").strip()
    if any(ch in text for ch in ("\r", "\n", "\x00")):
        raise ValueError(f"недопустимый перевод строки в INI-поле {field or 'value'}")
    return text


def _sanitize_ini_key(key: Any) -> str:
    text = _sanitize_ini_value(key, "key")
    if not text or any(ch in text for ch in ("=", "[", "]")):
        raise ValueError(f"недопустимое имя INI-ключа: {key!r}")
    return text


def _bracket_host(host: str) -> str:
    cleaned = _sanitize_ini_value(host, "host").strip("[]")
    return f"[{cleaned}]" if ":" in cleaned else cleaned


def build_wireproxy_config(
    server: AmneziaWGServer,
    listen_port: int,
    *,
    host: str = "127.0.0.1",
    default_mtu: int = DEFAULT_AWG_MTU,
    default_keepalive: int = DEFAULT_AWG_KEEPALIVE,
) -> str:
    """Собрать INI-конфиг для ``awg-wireproxy`` (``[Interface]`` + ``[Peer]`` + ``[Socks5]``)."""
    addrs = [_sanitize_ini_value(a, "Address") for a in (getattr(server, "local_address", None) or ["10.0.0.2/32"])]
    has_ipv6 = False
    for a in addrs:
        try:
            if ipaddress.ip_interface(a).ip.version == 6:
                has_ipv6 = True
                break
        except ValueError:
            continue

    mtu = _effective_mtu(server, default_mtu=default_mtu)
    keepalive = _effective_keepalive(server, default_keepalive=default_keepalive)
    dns_list = [_sanitize_ini_value(d, "DNS") for d in _filter_dns(getattr(server, "dns", None), has_ipv6=has_ipv6)]

    lines = [
        "[Interface]",
        f"PrivateKey = {_sanitize_ini_value(server.secret_key, 'PrivateKey')}",
        f"Address = {', '.join(addrs)}",
        f"DNS = {', '.join(dns_list)}",
        f"MTU = {mtu}",
    ]
    for key, val in (getattr(server, "awg", None) or {}).items():
        s_val = _sanitize_ini_value(val, str(key))
        if s_val:
            lines.append(f"{_sanitize_ini_key(key)} = {s_val}")

    lines.append("")
    lines.append("[Peer]")
    lines.append(f"PublicKey = {_sanitize_ini_value(server.peer_public_key, 'PublicKey')}")
    if server.preshared_key:
        lines.append(f"PresharedKey = {_sanitize_ini_value(server.preshared_key, 'PresharedKey')}")
    allowed = [_sanitize_ini_value(a, "AllowedIPs") for a in (getattr(server, "allowed_ips", None) or ["0.0.0.0/0", "::/0"])]
    lines.append(f"AllowedIPs = {', '.join(allowed)}")
    lines.append(f"Endpoint = {_bracket_host(server.address)}:{int(server.port)}")
    lines.append(f"PersistentKeepalive = {keepalive}")
    lines.append("")
    lines.append("[Socks5]")
    lines.append(f"BindAddress = {_bracket_host(host)}:{int(listen_port)}")
    return "\n".join(lines) + "\n"


# ── базовый класс и реализации ──────────────────────────────


class AwgBackend:
    """Абстрактный движок туннеля AmneziaWG."""

    engine: str = ""
    is_in_process: bool = False

    def __init__(self, server: AmneziaWGServer) -> None:
        self.server = server
        self.local_port: int = 0
        self.bind_interface_used: str = ""

    async def start(self) -> int:
        raise NotImplementedError

    async def stop(self) -> None:
        raise NotImplementedError

    def done(self) -> bool:
        return False

    def log_tail(self) -> list[str]:
        return []


class MihomoBackend(AwgBackend):
    """Обёртка над :class:`vless2socks.amneziawg.AmneziaWGTunnel`."""

    engine = "mihomo"
    is_in_process = False

    def __init__(
        self,
        server: AmneziaWGServer,
        *,
        listen_port: int = 0,
        runtime_dir: Path | None = None,
        exe: str = "",
        timeout: float = START_TIMEOUT,
        via: str = "",
        bind_interface: Optional[str] = None,
    ) -> None:
        super().__init__(server)
        self.tunnel = AmneziaWGTunnel(
            server,
            listen_port=listen_port,
            runtime_dir=runtime_dir,
            exe=exe,
            timeout=timeout,
            via=via,
            bind_interface=bind_interface,
        )

    async def start(self) -> int:
        port = await self.tunnel.start()
        self.local_port = port
        self.bind_interface_used = self.tunnel.bind_interface_used
        return port

    async def stop(self) -> None:
        await self.tunnel.stop()

    def done(self) -> bool:
        return self.tunnel.done()

    def log_tail(self) -> list[str]:
        return self.tunnel.log_tail()


class AwgWireproxyBackend(AwgBackend):
    """Внешний процесс ``awg-wireproxy`` (``amneziawg-go`` v3.1) с локальным SOCKS5."""

    engine = "awg-wireproxy"
    is_in_process = False

    def __init__(
        self,
        server: AmneziaWGServer,
        *,
        listen_port: int = 0,
        runtime_dir: Path | None = None,
        exe: str = "",
        base_dir: str | Path | None = None,
        timeout: float = START_TIMEOUT,
    ) -> None:
        super().__init__(server)
        self.listen_port = int(listen_port or 0)
        self.runtime_dir = Path(runtime_dir or (APP_DIR / "runtime"))
        self.exe = exe
        self.base_dir = base_dir
        self.timeout = timeout
        self.host = "127.0.0.1"
        self.config_path: Optional[Path] = None
        self.work_dir: Optional[Path] = None
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._reader: Optional[asyncio.Task] = None
        self._tail: deque[str] = deque(maxlen=40)

    async def start(self) -> int:
        exe_path = Path(self.exe) if self.exe else find_awg_wireproxy(base_dir=self.base_dir)
        if exe_path is None or not exe_path.is_file():
            raise AmneziaWGError(
                "awg-wireproxy не найден — скачайте командой: python tools/get_awg_wireproxy.py"
            )

        self.local_port = self.listen_port if self.listen_port > 0 else _free_port(self.host)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self._sweep_stale_dirs()
        self.work_dir = self.runtime_dir / f"awg-wireproxy-{os.getpid()}-{self.local_port}"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.work_dir / "wireproxy.conf"
        cfg_text = build_wireproxy_config(self.server, self.local_port, host=self.host)
        self.config_path.write_text(cfg_text, encoding="utf-8")

        log.info(
            "AmneziaWG (awg-wireproxy): %s:%s через %s, SOCKS5 %s:%d",
            self.server.address, self.server.port, exe_path.name, self.host, self.local_port,
        )
        try:
            self._proc = await asyncio.create_subprocess_exec(
                str(exe_path), "-c", str(self.config_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
                cwd=str(self.work_dir),
                **no_window_kwargs(),
            )
        except OSError as exc:
            self._cleanup_files()
            raise AmneziaWGError(f"не удалось запустить {exe_path}: {exc}") from None

        try:
            self._reader = asyncio.ensure_future(self._pump())
            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                if self._proc.returncode is not None:
                    await asyncio.sleep(0.15)
                    code = self._proc.returncode
                    diag = self._diagnose()
                    raise AmneziaWGError(f"awg-wireproxy завершился (код {code}): {diag}")
                if await _port_accepts(self.host, self.local_port):
                    # Конфиг прочитан — удаляем файл с закрытым ключом сразу.
                    self._cleanup_config()
                    self.server.local_socks_port = self.local_port
                    return self.local_port
                await asyncio.sleep(0.15)

            diag = self._diagnose()
            raise AmneziaWGError(f"awg-wireproxy не открыл SOCKS5 за {self.timeout:.0f} с: {diag}")
        except BaseException:
            await self.stop()
            raise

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
        self._cleanup_files()

    def done(self) -> bool:
        return self._proc is not None and self._proc.returncode is not None

    def log_tail(self) -> list[str]:
        return list(self._tail)

    def _cleanup_config(self) -> None:
        if self.config_path is not None:
            with contextlib.suppress(OSError):
                self.config_path.unlink()

    def _cleanup_files(self) -> None:
        self._cleanup_config()
        if self.work_dir is not None:
            shutil.rmtree(self.work_dir, ignore_errors=True)

    def _sweep_stale_dirs(self) -> None:
        now = time.time()
        for old in self.runtime_dir.glob("awg-wireproxy-*"):
            with contextlib.suppress(OSError):
                if not old.is_dir():
                    continue
                cfg = old / "wireproxy.conf"
                if cfg.is_file() and now - cfg.stat().st_mtime > 2 * self.timeout:
                    cfg.unlink()
                if now - old.stat().st_mtime > STALE_DIR_TTL_S:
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
                log.info("awg-wireproxy: %s", line)
        except (asyncio.CancelledError, ConnectionError):
            return

    def _diagnose(self) -> str:
        lines = [ln for ln in self._tail if ln.strip()]
        return lines[-1] if lines else "нет вывода"


class XrayNativeBackend(AwgBackend):
    """Встроенный движок Xray: не поднимает внешний процесс, outbound ``wireguard`` строится в Xray."""

    engine = "xray-native"
    is_in_process = True

    def __init__(self, server: AmneziaWGServer) -> None:
        super().__init__(server)

    async def start(self) -> int:
        if not is_xray_wg_compatible(self.server):
            raise AmneziaWGError(
                "xray-native не поддерживает параметры обфускации этого профиля AmneziaWG"
            )
        self.local_port = 0
        self.server.local_socks_port = 0
        log.info(
            "AmneziaWG (xray-native): %s:%s — нативный wireguard outbound в xray без процесса mihomo",
            self.server.address, self.server.port,
        )
        return 0

    async def stop(self) -> None:
        return None

    def done(self) -> bool:
        return False

    def log_tail(self) -> list[str]:
        return []


def create_backend(
    engine: str,
    server: AmneziaWGServer,
    *,
    via: str = "",
    bind_interface: Optional[str] = None,
    listen_port: int = 0,
    runtime_dir: Path | None = None,
    exe: str = "",
    timeout: float = START_TIMEOUT,
    base_dir: str | Path | None = None,
) -> AwgBackend:
    """Создать конкретный экземпляр :class:`AwgBackend` по имени движка."""
    eng = str(engine or "").strip().lower()
    if eng == "mihomo":
        return MihomoBackend(
            server,
            listen_port=listen_port,
            runtime_dir=runtime_dir,
            exe=exe,
            timeout=timeout,
            via=via,
            bind_interface=bind_interface,
        )
    if eng == "awg-wireproxy":
        return AwgWireproxyBackend(
            server,
            listen_port=listen_port,
            runtime_dir=runtime_dir,
            exe=exe,
            base_dir=base_dir,
            timeout=timeout,
        )
    if eng == "xray-native":
        return XrayNativeBackend(server)
    raise AmneziaWGError(f"неизвестный движок AmneziaWG: {engine!r}")
