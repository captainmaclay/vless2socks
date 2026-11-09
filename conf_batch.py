"""Пакетное добавление конфигов WireGuard, AirVPN и AmneziaWG: файлы, папки, .zip и текст из буфера.

Ядро без окна: tkinter и gui сюда не импортируются. Строка url собирается так же, как при сохранении
диалога WireGuard в gui.py: сервер из vless2socks/url.py и его to_url().

Секреты: в error и name не попадает ни строка конфига, ни текст исключения configparser (он цитирует
строку файла вместе с PrivateKey). Логов модуль не пишет.
"""

from __future__ import annotations

import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from vless2socks.url import (
    AmneziaWGServer, ConfigError, parse_amneziawg_url, parse_wireguard_conf, parse_wireguard_url,
)

#: Предел размера одного конфига и одной записи архива.
MAX_CONF_BYTES = 1024 * 1024
#: Сколько записей архива смотрим; остальные пропускаем с ошибкой в списке.
MAX_ZIP_ENTRIES = 500

WG_SCHEMES = ("wireguard://", "wg://")
#: Те же схемы, что AWG_SCHEMES в gui.py (gui отсюда импортировать нельзя).
AWG_SCHEMES = ("amneziawg://", "awg://")

NO_NAME = "Без имени"
IN_THIS_LIST = "в этом списке"
_NOT_A_CONFIG = "не похоже на конфигурацию WireGuard или AmneziaWG"

_LINK_RE = re.compile(r"(?:wireguard|wg|amneziawg|awg)://[^\s\"'<>]+", re.IGNORECASE)
_SECTION_RE = re.compile(r"\[\s*(interface|peer)\s*\]", re.IGNORECASE)
_QUOTED_RE = re.compile(r"\"([^\"]+)\"|'([^']+)'")
_ONLY_QUOTED_RE = re.compile(r"(?:\s*(?:\"[^\"]+\"|'[^']+')\s*)+")
_ABSOLUTE_RE = re.compile(r"[A-Za-z]:[\\/]|\\\\")
_COMMENT_NAME_RE = re.compile(r"name\s*[:=]\s*(.+)", re.IGNORECASE)
#: Похоже на ключ WireGuard (44 символа base64): такое не показываем нигде.
_KEY_RE = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")


@dataclass
class ConfItem:
    source: str          # путь файла, "архив.zip!имя.conf" или "" для текста из буфера
    name: str            # имя прокси: имя файла без расширения, для текста - из комментария/endpoint
    kind: str = ""       # "wireguard" | "amneziawg"; "" при ошибке
    provider: str = ""   # "airvpn" или ""
    url: str = ""        # готовая строка для cfg["url"]
    endpoint: str = ""   # host:port для показа
    error: str = ""      # непусто: разобрать не удалось, текст по-русски
    duplicate: str = ""  # непусто: имя уже существующего прокси или "в этом списке"


def _decode(data: bytes) -> str:
    """Текст файла: кодировки parse_wireguard_conf (UTF-8, затем cp1251) плюс BOM Блокнота."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1251", errors="replace")


def _is_comment(line: str) -> bool:
    return line.startswith(("#", ";"))


def _prepare(text: str) -> str:
    """Текст для parse_wireguard_conf. Обходит то, на чём спотыкается его configparser: отступы
    (строка с отступом - продолжение прошлой), [interface] в другом регистре и % в PostUp (%i)."""
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        section = _SECTION_RE.fullmatch(line)
        lines.append(f"[{section.group(1).capitalize()}]" if section else line.replace("%", "%%"))
    # Перевод строки в конце: иначе короткий текст parse_wireguard_conf примет за путь к файлу.
    return "\n".join(lines) + "\n"


def _safe_error(exc: Exception) -> str:
    """Текст ошибки без секретов: свои сообщения url.py, но не цитаты configparser."""
    message = str(exc)
    if isinstance(exc, ConfigError) and not message.startswith("некорректный формат"):
        return _KEY_RE.sub("***", message)
    return _NOT_A_CONFIG


def _endpoint(srv) -> str:
    host = f"[{srv.address}]" if ":" in srv.address else srv.address
    return f"{host}:{srv.port}"


def _parse_link(url: str):
    """Сервер из ссылки wireguard:// wg:// amneziawg:// awg://; чужая схема - ConfigError."""
    # В ссылке, написанной не нами, + в ключе base64 не экранирован, а разбор запроса делает из него
    # пробел (в начале ключа - вовсе теряет). Наш to_url() всегда пишет %2B и %20.
    head, hash_, fragment = str(url or "").strip().partition("#")
    text = head.replace("+", "%2B") + hash_ + fragment
    lower = text.lower()
    if lower.startswith(WG_SCHEMES):
        return parse_wireguard_url(text, strict=False)
    if lower.startswith(AWG_SCHEMES):
        return parse_amneziawg_url(text, strict=False)
    raise ConfigError(_NOT_A_CONFIG)


def _server_url(srv) -> str:
    """srv.to_url() с проверкой обратным разбором. to_url() пишет IPv6-адрес без скобок, такую ссылку
    разобрать нельзя, поэтому здесь скобки ставим сами."""
    url = srv.to_url()
    if ":" in srv.address:
        scheme, _, rest = url.partition("://")
        plain = f"{srv.address}:{srv.port}"
        url = f"{scheme}://[{srv.address}]:{srv.port}{rest[len(plain):]}"
    try:
        back = _parse_link(url)
    except Exception:
        back = None
    if back is None or (back.address.lower(), back.port, back.secret_key) != (
            srv.address.lower(), srv.port, srv.secret_key):
        raise ConfigError("адрес сервера нельзя записать в ссылку")
    return url


def _from_server(srv, source: str, name: str, provider: str = "") -> ConfItem:
    srv.remark = name
    try:
        url = _server_url(srv)
    except Exception as exc:
        return ConfItem(source=source, name=name, error=_safe_error(exc))
    return ConfItem(source=source, name=name, url=url, provider=provider, endpoint=_endpoint(srv),
                    kind="amneziawg" if isinstance(srv, AmneziaWGServer) else "wireguard")


def _comment_name(text: str) -> str:
    """Имя из комментариев: "# Name = x" важнее, иначе первый осмысленный комментарий."""
    plain = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not _is_comment(line):
            continue
        body = line.lstrip("#; \t").strip()
        named = _COMMENT_NAME_RE.match(body)
        candidate = named.group(1).strip() if named else body
        if len(candidate) > 64 or not re.search(r"\w", candidate) or _KEY_RE.search(candidate):
            continue
        if named:
            return candidate
        if "=" not in body and not plain:      # "# PrivateKey = ..." - закомментированная настройка
            plain = candidate
    return plain


def _is_airvpn(file_names, text: str) -> bool:
    if any(n.lower().startswith("airvpn") for n in file_names):
        return True
    return any(_is_comment(line.strip()) and "airvpn" in line.lower() for line in text.splitlines())


def _from_conf(text: str, source: str, name: str = "", file_names=()) -> ConfItem:
    """Один конфиг из текста. Без name имя берётся из комментария или endpoint."""
    name = name or _comment_name(text)
    try:
        srv = parse_wireguard_conf(_prepare(text), remark=name, strict=False)
    except Exception as exc:
        return ConfItem(source=source, name=name or NO_NAME, error=_safe_error(exc))
    provider = "airvpn" if _is_airvpn(file_names, text) else ""
    return _from_server(srv, source, name or _endpoint(srv), provider)


def _from_bytes(data: bytes, source: str, name: str, file_names) -> ConfItem:
    text = _decode(data)
    sections = [_SECTION_RE.fullmatch(line.strip()) for line in text.splitlines()]
    if sum(1 for m in sections if m and m.group(1).lower() == "interface") > 1:
        # configparser молча слил бы их в один конфиг с ключами из разных серверов
        return ConfItem(source=source, name=name, error="в файле несколько конфигураций, добавьте их вставкой текста")
    return _from_conf(text, source, name, file_names)


def _from_file(path: str) -> ConfItem:
    stem = Path(path).stem or path
    try:
        if os.path.getsize(path) > MAX_CONF_BYTES:
            return ConfItem(source=path, name=stem, error="файл больше 1 МБ")
        with open(path, "rb") as f:
            data = f.read(MAX_CONF_BYTES + 1)
    except OSError:
        return ConfItem(source=path, name=stem, error="не удалось прочитать файл")
    if len(data) > MAX_CONF_BYTES:
        return ConfItem(source=path, name=stem, error="файл больше 1 МБ")
    return _from_bytes(data, path, stem, (Path(path).name,))


def _from_folder(path: str) -> list[ConfItem]:
    try:
        with os.scandir(path) as entries:
            found = sorted(e.path for e in entries if e.name.lower().endswith(".conf") and e.is_file())
    except OSError:
        return [ConfItem(source=path, name=Path(path).name or path, error="не удалось прочитать папку")]
    if not found:
        return [ConfItem(source=path, name=Path(path).name or path, error="в папке нет файлов .conf")]
    return [_from_file(p) for p in found]


def _entry_name(info: zipfile.ZipInfo) -> str:
    """Имя записи архива. Без флага UTF-8 zipfile читает его как cp437, а кириллицу там пишут в cp866."""
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            raw = name.encode("cp437")
            try:
                name = raw.decode("utf-8")
            except UnicodeDecodeError:
                name = raw.decode("cp866")
        except UnicodeError:
            pass
    return name.replace("\\", "/")


def _wanted_entry(name: str) -> bool:
    parts = name.split("/")
    return (name.lower().endswith(".conf") and ".." not in parts and "__MACOSX" not in parts
            and not parts[-1].startswith("._"))


def _from_entry(archive, info: zipfile.ZipInfo, path: str, name: str) -> ConfItem:
    source = f"{path}!{name}"
    base = name.rsplit("/", 1)[-1]
    stem = Path(base).stem or base
    if info.file_size > MAX_CONF_BYTES:
        return ConfItem(source=source, name=stem, error="файл больше 1 МБ")
    try:
        with archive.open(info) as f:
            data = f.read(MAX_CONF_BYTES + 1)
    except RuntimeError:
        return ConfItem(source=source, name=stem, error="файл в архиве защищён паролем")
    except Exception:
        return ConfItem(source=source, name=stem, error="не удалось прочитать файл из архива")
    if len(data) > MAX_CONF_BYTES:
        return ConfItem(source=source, name=stem, error="файл больше 1 МБ")
    return _from_bytes(data, source, stem, (base, Path(path).name))


def _from_zip(path: str) -> list[ConfItem]:
    """Конфиги архива. Записи читаются только в память, на диск ничего не распаковывается."""
    stem = Path(path).stem or path
    items: list[ConfItem] = []
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            for info in infos[:MAX_ZIP_ENTRIES]:
                name = _entry_name(info)
                if not info.is_dir() and _wanted_entry(name):
                    items.append(_from_entry(archive, info, path, name))
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError, EOFError):
        items.append(ConfItem(source=path, name=stem, error="не удалось прочитать архив"))
        return items
    if len(infos) > MAX_ZIP_ENTRIES:
        items.append(ConfItem(source=path, name=stem,
                              error=f"в архиве больше {MAX_ZIP_ENTRIES} записей, остальные пропущены"))
    elif not items:
        items.append(ConfItem(source=path, name=stem, error="в архиве нет файлов .conf"))
    return items


def read_paths(paths) -> list[ConfItem]:
    """Файлы, папки (только *.conf верхнего уровня) и .zip. Ошибка файла остаётся в его ConfItem."""
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    items: list[ConfItem] = []
    for entry in paths or ():
        path = os.fspath(entry).strip().strip('"')
        try:
            if os.path.isdir(path):
                items.extend(_from_folder(path))
            elif not os.path.exists(path):
                items.append(ConfItem(source=path, name=Path(path).stem or path, error="файл не найден"))
            elif path.lower().endswith(".zip"):
                items.extend(_from_zip(path))
            else:
                items.append(_from_file(path))
        except Exception:
            items.append(ConfItem(source=path, name=Path(path).stem or path, error="не удалось прочитать файл"))
    return items


def _looks_like_path(text: str) -> bool:
    if _ABSOLUTE_RE.match(text):
        return True
    return text.lower().endswith((".conf", ".zip")) and "=" not in text


def _paths_in(line: str) -> list[str]:
    """Пути строки: один без кавычек или несколько в кавычках."""
    if _ONLY_QUOTED_RE.fullmatch(line):
        quoted = [a or b for a, b in _QUOTED_RE.findall(line)]
        return [p for p in quoted if _looks_like_path(p) or os.path.exists(p)]
    return [line] if _looks_like_path(line) else []


def _from_link(link: str) -> ConfItem:
    link = link.rstrip(",;")
    try:
        srv = _parse_link(link)
    except Exception as exc:
        return ConfItem(source="", name=NO_NAME, error=_safe_error(exc))
    return _from_server(srv, "", srv.remark or _endpoint(srv))


def read_text(text: str) -> list[ConfItem]:
    """Текст из буфера: конфиги подряд (делятся по [Interface]), пути и ссылки вперемешку.

    Пути читаются только из самого буфера: строки внутри файлов и записей архива путями не считаются.
    """
    text = str(text or "").lstrip("﻿")
    if not text.strip():
        return []
    items: list[ConfItem] = []
    block: list[str] | None = None     # строки текущего конфига
    comments: list[str] = []           # комментарии вне конфига: достанутся следующему [Interface]
    junk = False                       # идёт подряд мусор: он станет одной строкой в списке

    def close_block() -> None:
        nonlocal block
        if block is not None:
            items.append(_from_conf("\n".join(block), ""))
            block = None

    def close_junk() -> None:
        nonlocal junk
        if junk:
            items.append(ConfItem(source="", name=NO_NAME, error="не похоже на конфигурацию, ссылку или путь к файлу"))
            junk = False

    for raw in text.splitlines():
        line = raw.strip()
        section = _SECTION_RE.fullmatch(line)
        if section and section.group(1).lower() == "interface":
            close_junk()
            if block is not None:      # комментарии в хвосте прошлого конфига - заголовок этого
                while block and (not block[-1] or _is_comment(block[-1])):
                    comments.insert(0, block.pop())
                close_block()
            block, comments = comments + [line], []
        elif _is_comment(line):
            (comments if block is None else block).append(line)
        elif _LINK_RE.search(line) or _paths_in(line):
            close_block()
            close_junk()
            comments = []
            links = _LINK_RE.findall(line)
            for link in links:
                items.append(_from_link(link))
            if not links:
                items.extend(read_paths(_paths_in(line)))
        elif block is not None and (not line or section or "=" in line):
            block.append(line)
        elif line:
            close_block()
            junk = True
        else:
            close_junk()
    close_block()
    close_junk()
    if not items:                      # одни комментарии
        items.append(ConfItem(source="", name=NO_NAME, error="не похоже на конфигурацию, ссылку или путь к файлу"))
    return items


def _duplicate_key(url):
    """(адрес, порт, приватный ключ) или None: чужие и битые ссылки ни с чем не совпадают."""
    text = str(url or "").strip()
    try:
        if "[interface]" in text.lower():
            srv = parse_wireguard_conf(_prepare(text), strict=False)
        else:
            srv = _parse_link(text)
        return srv.address.lower(), srv.port, srv.secret_key
    except Exception:
        return None


def mark_duplicates(items, existing) -> list[ConfItem]:
    """Заполнить duplicate: тот же endpoint и тот же приватный ключ. existing: (имя, url)."""
    known = {}
    for entry in existing or ():
        try:
            name, url = entry
        except (TypeError, ValueError):
            continue
        key = _duplicate_key(url)
        if key is not None:
            known.setdefault(key, str(name or NO_NAME))
    for item in items:
        item.duplicate = ""
        key = _duplicate_key(item.url) if item.url and not item.error else None
        if key is None:
            continue
        item.duplicate = known.get(key, "")
        known.setdefault(key, IN_THIS_LIST)
    return items


def unique_names(items, taken) -> None:
    """Одинаковые имена -> "имя (2)" и т.д., регистр не учитывается. Имя в url меняется вместе с name."""
    used = {str(name).strip().casefold() for name in taken or ()}
    for item in items:
        if item.error:
            continue
        base = item.name or NO_NAME
        name, number = base, 1
        while name.casefold() in used:
            number += 1
            name = f"{base} ({number})"
        used.add(name.casefold())
        if name != item.name:
            item.name = name
            if item.url:
                item.url = f"{item.url.partition('#')[0]}#{quote(name, safe='')}"
