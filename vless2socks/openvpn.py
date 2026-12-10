"""OpenVPN как источник трафика для локального SOCKS5.

Схема: openvpn.exe поднимает свой адаптер (DCO или TAP-Windows6), но системные
маршруты и DNS не трогает — redirect-gateway, block-outside-dns и dhcp-option
отбрасываются. Вместо этого на адаптер туннеля ставится маршрут по умолчанию
с метрикой 9999: системе он не мешает, а xray, привязанный к адаптеру
(sockopt.interface), уходит через него в интернет. Так каждый профиль OpenVPN
становится обычным SOCKS5-портом, как VLESS или WireGuard.

Без прав администратора openvpn.exe запускается через OpenVPN Interactive
Service (именованный канал \\\\.\\pipe\\openvpn\\service), как это делает
openvpn-gui. Управление — через management-интерфейс в режиме клиента:
openvpn сам подключается к нашему порту и завершается, если связь пропала,
так что туннель не переживает упавший main.py.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .logging_setup import get_logger

log = get_logger("openvpn")

__all__ = [
    "OpenVPNError",
    "OpenVPNTunnel",
    "INLINE_TAGS",
    "build_profile",
    "find_openvpn",
    "parse_ovpn",
    "profile_needs_auth",
]

SERVICE_PIPE = r"\\.\pipe\openvpn\service"
#: Метрика маршрута по умолчанию на адаптере туннеля: заведомо хуже системного.
TUNNEL_ROUTE_METRIC = 9999
CONNECT_TIMEOUT = 60.0

#: Блоки, которые можно вставить в .ovpn прямо текстом (<ca>...</ca>).
INLINE_TAGS = ("ca", "cert", "key", "tls-auth", "tls-crypt", "tls-crypt-v2", "pkcs12", "extra-certs", "secret")
#: Директивы, которые ссылаются на внешний файл и которые мы встраиваем в профиль.
_FILE_DIRECTIVES = {"ca", "cert", "key", "tls-auth", "tls-crypt", "tls-crypt-v2", "pkcs12", "extra-certs", "secret"}
#: Бинарные блоки (PKCS#12) встраиваются в base64.
_BINARY_TAGS = {"pkcs12"}


class OpenVPNError(RuntimeError):
    """Туннель не поднялся или упал; текст — для пользователя."""


# ── поиск бинарника ─────────────────────────────────────────

def find_openvpn(explicit: str = "") -> Optional[Path]:
    """Путь к openvpn.exe: явный, Program Files, PATH."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", "")):
            if base:
                candidates.append(Path(base) / "OpenVPN" / "bin" / "openvpn.exe")
    found = shutil.which("openvpn")
    if found:
        candidates.append(Path(found))
    for c in candidates:
        if c.is_file():
            return c
    return None


# ── профиль ─────────────────────────────────────────────────

@dataclass
class OvpnInfo:
    """Главное из .ovpn: куда подключаться и чего не хватает."""
    remote: str = ""
    port: int = 1194
    proto: str = "udp"
    inline: set[str] = field(default_factory=set)
    #: Директивы, указывающие на внешние файлы: {"ca": "ca.crt", ...}
    files: dict[str, str] = field(default_factory=dict)
    auth_user_pass: bool = False


_BLOCK_RE = re.compile(r"<([a-z0-9-]+)>(.*?)</\1>", re.S | re.I)


def parse_ovpn(text: str) -> OvpnInfo:
    info = OvpnInfo()
    body = _BLOCK_RE.sub(lambda m: info.inline.add(m.group(1).lower()) or "", text)
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        parts = line.split()
        key = parts[0].lower()
        if key == "remote" and len(parts) >= 2 and not info.remote:
            info.remote = parts[1]
            if len(parts) >= 3 and parts[2].isdigit():
                info.port = int(parts[2])
            if len(parts) >= 4:
                info.proto = parts[3].lower()
        elif key == "port" and len(parts) >= 2 and parts[1].isdigit():
            info.port = int(parts[1])
        elif key == "proto" and len(parts) >= 2:
            info.proto = parts[1].lower()
        elif key == "auth-user-pass":
            info.auth_user_pass = True
        elif key in _FILE_DIRECTIVES and len(parts) >= 2 and parts[1] != "[inline]":
            info.files[key] = parts[1].strip('"')
    info.proto = "tcp" if info.proto.startswith("tcp") else "udp"
    return info


def profile_needs_auth(text: str) -> bool:
    return parse_ovpn(text).auth_user_pass


def _inline_block(tag: str, data: bytes) -> str:
    if tag in _BINARY_TAGS:
        import base64
        payload = base64.encodebytes(data).decode("ascii").strip()
    else:
        payload = data.decode("utf-8", "replace").strip()
    return f"<{tag}>\n{payload}\n</{tag}>"


def build_profile(
    ovpn_text: str,
    dest_dir: Path,
    *,
    attachments: Optional[dict[str, Path]] = None,
    base_dir: Optional[Path] = None,
    username: str = "",
    password: str = "",
    key_password: str = "",
    key_direction: str = "",
) -> Path:
    """Собрать самодостаточный client.ovpn: все сертификаты и ключи — внутри.

    :param attachments: файлы, выбранные в диалоге ({"ca": путь, "pkcs12": путь, ...}),
        они заменяют одноимённые директивы и блоки исходного профиля.
    :param base_dir: где искать файлы, на которые ссылается исходный .ovpn (ca ca.crt).
    Логин/пароль и пароль ключа кладутся рядом (auth.txt, askpass.txt).
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    attachments = {k: Path(v) for k, v in (attachments or {}).items() if v}
    text = ovpn_text.replace("\r\n", "\n")

    # выбранные файлы перекрывают встроенные блоки
    for tag in attachments:
        text = re.sub(rf"<{re.escape(tag)}>.*?</{re.escape(tag)}>\n?", "", text, flags=re.S | re.I)

    blocks: list[str] = []
    kept: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        parts = line.split()
        key = parts[0].lower() if parts and line[0] not in "#;" else ""
        if key in _FILE_DIRECTIVES:
            if key in attachments:
                continue  # придёт из выбранного файла
            if len(parts) >= 2 and parts[1] != "[inline]":
                ref = Path(parts[1].strip('"'))
                if not ref.is_absolute() and base_dir is not None:
                    ref = base_dir / ref
                if not ref.is_file():
                    raise OpenVPNError(f"профиль ссылается на файл {parts[1]}, но его нет — выберите его в диалоге")
                blocks.append(_inline_block(key, ref.read_bytes()))
                if key == "tls-auth" and len(parts) >= 3:
                    kept.append(f"key-direction {parts[2]}")
                continue
        if key in ("auth-user-pass", "askpass", "management", "log", "log-append", "daemon"):
            continue  # их выставляем сами
        kept.append(raw.rstrip())
    for tag, path in attachments.items():
        if not path.is_file():
            raise OpenVPNError(f"файл не найден: {path}")
        blocks.append(_inline_block(tag, path.read_bytes()))
    if key_direction and not any(k.strip().startswith("key-direction") for k in kept):
        kept.append(f"key-direction {key_direction}")

    info = parse_ovpn("\n".join(kept + blocks))
    if not info.remote:
        raise OpenVPNError("в профиле нет директивы remote (адрес сервера)")
    if "pkcs12" not in info.inline and "ca" not in info.inline:
        raise OpenVPNError("нет сертификата CA: добавьте ca.crt или PKCS#12 (.p12)")

    auth_file = dest_dir / "auth.txt"
    if username:
        kept.append("auth-user-pass auth.txt")
        auth_file.write_text(f"{username}\n{password}\n", encoding="utf-8")
    elif auth_file.exists():
        auth_file.unlink()
    askpass = dest_dir / "askpass.txt"
    if key_password:
        kept.append("askpass askpass.txt")
        askpass.write_text(key_password + "\n", encoding="utf-8")
    elif askpass.exists():
        askpass.unlink()

    out = dest_dir / "client.ovpn"
    out.write_text("\n".join(kept).rstrip() + "\n" + "\n".join(blocks) + "\n", encoding="utf-8", newline="\n")
    return out


# ── запуск ─────────────────────────────────────────────────

def _quote(arg: str) -> str:
    return f'"{arg}"' if (" " in arg or not arg) else arg


#: Push-опции сервера, которые изменили бы маршруты/DNS всей системы.
_PULL_FILTERS = ("redirect-gateway", "redirect-private", "block-outside-dns", "dhcp-option", "route ", "route-ipv6", "register-dns")

_DEVICE_RE = re.compile(r"(?:tap-windows6|dco|wintun|ovpn-dco)\S* device \[([^\]]+)\] opened", re.I)
_DNS_RE = re.compile(r"dhcp-option DNS ([0-9.]+)")


@dataclass
class TunnelState:
    interface: str = ""
    local_ip: str = ""
    dns: list[str] = field(default_factory=list)


class OpenVPNTunnel:
    """Один туннель OpenVPN на время жизни SOCKS5-порта."""

    def __init__(self, profile: Path, *, via: str = "", openvpn_path: str = "", timeout: float = CONNECT_TIMEOUT):
        self.profile = Path(profile)
        self.via = via
        self.openvpn_path = openvpn_path
        self.timeout = timeout
        self.state = TunnelState()
        self.pid: Optional[int] = None
        self._server: Optional[asyncio.base_events.Server] = None
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._connected = asyncio.Event()
        self._closed = asyncio.Event()
        self._error = ""
        self._pipe: Any = None
        self._direct: Optional[subprocess.Popen] = None
        self._log_tail: list[str] = []
        self._reader_task: Optional[asyncio.Task] = None

    # публичное API
    async def start(self) -> TunnelState:
        exe = find_openvpn(self.openvpn_path)
        if exe is None:
            raise OpenVPNError(
                "OpenVPN не установлен. Установите OpenVPN Community 2.6+ "
                "(winget install OpenVPNTechnologies.OpenVPN) и повторите."
            )
        if not self.profile.is_file():
            raise OpenVPNError(f"профиль не найден: {self.profile}")

        accepted = asyncio.Event()

        async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            if self._writer is not None:
                writer.close()
                return
            self._reader, self._writer = reader, writer
            accepted.set()

        self._server = await asyncio.start_server(on_client, "127.0.0.1", 0)
        mport = self._server.sockets[0].getsockname()[1]

        options = self._options(mport)
        workdir = str(self.profile.parent)
        try:
            # служба работает и под админом; напрямую — только если её нет
            if not os.path.exists(SERVICE_PIPE):
                self._spawn_direct(exe, workdir, options)
            else:
                await asyncio.to_thread(self._spawn_via_service, workdir, options)
        except OSError as exc:
            await self._shutdown_server()
            raise OpenVPNError(f"не удалось запустить openvpn: {exc}") from None

        try:
            await asyncio.wait_for(accepted.wait(), 15)
        except asyncio.TimeoutError:
            await self.stop()
            raise OpenVPNError("openvpn не подключился к управлению: " + self._diagnose()) from None

        self._reader_task = asyncio.ensure_future(self._read_management())
        await self._send("log on all")
        await self._send("state on")
        await self._send("hold release")
        try:
            await asyncio.wait_for(self._wait_connected(), self.timeout)
        except asyncio.TimeoutError:
            await self.stop()
            raise OpenVPNError(f"нет подключения за {int(self.timeout)} с: " + self._diagnose()) from None
        if self._error:
            await self.stop()
            raise OpenVPNError(self._error)
        if not self.state.interface:
            await self.stop()
            raise OpenVPNError("туннель поднялся, но имя адаптера не определилось: " + self._diagnose())
        log.info("OpenVPN: подключено, адаптер %s, IP %s, DNS %s",
                 self.state.interface, self.state.local_ip, ",".join(self.state.dns) or "—")
        return self.state

    def done(self) -> bool:
        return self._closed.is_set()

    async def wait_closed(self) -> None:
        await self._closed.wait()

    async def stop(self) -> None:
        if self._writer is not None and not self._closed.is_set():
            try:
                await self._send("signal SIGTERM")
                await asyncio.wait_for(self._closed.wait(), 5)
            except Exception:
                pass
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
        if self.pid and not self._closed.is_set():
            # management-client завершит openvpn сам, но не ждём его вечно
            try:
                subprocess.run(["taskkill", "/PID", str(self.pid), "/T", "/F"], capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
            except Exception:
                pass
        if self._direct is not None and self._direct.poll() is None:
            self._direct.kill()
        if self._pipe is not None:
            try:
                self._pipe.close()
            except Exception:
                pass
            self._pipe = None
        if self._reader_task is not None:
            self._reader_task.cancel()
        self._closed.set()
        await self._shutdown_server()

    def log_tail(self) -> list[str]:
        return list(self._log_tail)

    # внутреннее
    def _options(self, mport: int) -> list[str]:
        opts = [
            "--config", str(self.profile),
            "--management", "127.0.0.1", str(mport), "--management-client",
            "--management-hold",
            "--route-nopull",
            "--route", "0.0.0.0", "0.0.0.0", "vpn_gateway", str(TUNNEL_ROUTE_METRIC),
            "--auth-retry", "none",
            "--verb", "3",
        ]
        for f in _PULL_FILTERS:
            opts += ["--pull-filter", "ignore", f]
        if self.via:
            host, _, port = self.via.rpartition(":")
            opts += ["--socks-proxy", host, port]
        return opts

    def _spawn_via_service(self, workdir: str, options: list[str]) -> None:
        """Протокол openvpnserv: UTF-16 "workdir\\0options\\0stdin\\0", ответ "0x<err>\\n0x<pid>\\n..."."""
        cmdline = " ".join(_quote(o) for o in options)
        msg = (workdir + "\0" + cmdline + "\0" + "" + "\0").encode("utf-16-le")
        pipe = open(SERVICE_PIPE, "r+b", buffering=0)
        pipe.write(msg)
        reply = pipe.read(4096).decode("utf-16-le", "replace").split("\n")
        code = int(reply[0], 16) if reply and reply[0].startswith("0x") else -1
        if code != 0:
            pipe.close()
            text = " ".join(r for r in reply[1:] if r).strip()
            raise OpenVPNError(f"служба OpenVPN отказала (код 0x{code & 0xffffffff:08x}): {text}. "
                               "Пользователь должен входить в группу Administrators или «OpenVPN Administrators».")
        try:
            self.pid = int(reply[1], 16)
        except (IndexError, ValueError):
            self.pid = None
        self._pipe = pipe  # держим канал: служба шлёт в него код завершения

    def _spawn_direct(self, exe: Path, workdir: str, options: list[str]) -> None:
        self._direct = subprocess.Popen(
            [str(exe), *options], cwd=workdir,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        self.pid = self._direct.pid

    async def _send(self, cmd: str) -> None:
        if self._writer is None:
            return
        self._writer.write((cmd + "\n").encode())
        await self._writer.drain()

    async def _wait_connected(self) -> None:
        while not self._connected.is_set():
            if self._closed.is_set():
                return
            await asyncio.sleep(0.2)

    async def _read_management(self) -> None:
        assert self._reader is not None
        try:
            while True:
                raw = await self._reader.readline()
                if not raw:
                    break
                self._handle_line(raw.decode("utf-8", "replace").rstrip("\r\n"))
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            if not self._connected.is_set() and not self._error:
                self._error = "openvpn завершился до подключения: " + self._diagnose()
            self._closed.set()

    def _handle_line(self, line: str) -> None:
        if line.startswith(">LOG:"):
            text = line.split(",", 2)[-1]
            self._remember(text)
            m = _DEVICE_RE.search(text)
            if m:
                self.state.interface = m.group(1)
            if "PUSH_REPLY" in text:
                self.state.dns = _DNS_RE.findall(text)
            if "AUTH_FAILED" in text:
                self._error = "сервер отверг логин/пароль (AUTH_FAILED)"
        elif line.startswith(">STATE:"):
            parts = line[len(">STATE:"):].split(",")
            if len(parts) >= 2:
                self._remember(f"state {parts[1]}")
                if parts[1] == "CONNECTED":
                    if len(parts) >= 4:
                        self.state.local_ip = parts[3]
                    self._connected.set()
                elif parts[1] == "EXITING" and len(parts) >= 3 and parts[2]:
                    if not self._connected.is_set() and not self._error:
                        self._error = f"openvpn завершился ({parts[2]}): " + self._diagnose()
        elif line.startswith(">PASSWORD:Verification Failed"):
            self._error = "сервер отверг логин/пароль (AUTH_FAILED)"
        elif line.startswith(">PASSWORD:Need"):
            self._error = "профиль запросил пароль, которого нет в настройках (логин/пароль или пароль ключа)"
            asyncio.ensure_future(self._send("signal SIGTERM"))
        elif line.startswith(">FATAL:"):
            self._remember(line)
            self._error = line[len(">FATAL:"):]

    def _remember(self, text: str) -> None:
        self._log_tail.append(text)
        del self._log_tail[:-40]

    def _diagnose(self) -> str:
        interesting = [l for l in self._log_tail if re.search(r"error|fail|fatal|denied|cannot|refused|in use", l, re.I)]
        return (interesting or self._log_tail or ["лог пуст"])[-1]

    async def _shutdown_server(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None


def profile_dir(root: Path, instance_id) -> Path:
    """Directory storing the self-contained client.ovpn for an instance."""
    return Path(root) / "instances" / "openvpn" / str(instance_id)


def summary(url: str) -> str:
    """One-line human summary of an openvpn:// URL."""
    if not str(url or "").lower().startswith(("openvpn://", "ovpn://")):
        try:
            from i18n import t
            return t("openvpn_not_configured")
        except Exception:
            return "OpenVPN not configured"
    try:
        from vless2socks.url import parse_openvpn_url
        srv = parse_openvpn_url(url)
    except Exception:
        return url
    name = f"[{srv.remark}] " if srv.remark else ""
    via_lbl = "via"
    try:
        from i18n import t
        via_lbl = t("ovpn_via_short")
    except Exception:
        pass
    via = f" • {via_lbl} {srv.via}" if srv.via else ""
    return f"{name}{srv.address}:{srv.port}/{srv.proto} (OpenVPN{via})"


