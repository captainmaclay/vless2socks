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
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

from .logging_setup import get_logger
from .noconsole import no_window_kwargs
from .paths import APP_DIR

log = get_logger("amneziawg")

__all__ = [
    "AmneziaWGError", "AmneziaWGTunnel", "amnezia_option", "build_mihomo_config",
    "find_mihomo", "ensure_mihomo", "EXE",
    "DEFAULT_AWG_MTU", "MAX_AWG_MTU", "CHAINED_AWG_MAX_MTU", "CHAINED_AWG_PADDED_MAX_MTU",
    "DEFAULT_AWG_KEEPALIVE", "DEFAULT_AWG_DNS", "STALE_DIR_TTL_S",
    "BIND_SETTING", "BIND_AUTO", "ALLOW_TETHERING_KEY", "bind_setting", "allow_tethering_enabled",
    "resolve_bind_interface", "physical_interface",
]

EXE = "mihomo.exe" if sys.platform == "win32" else "mihomo"
START_TIMEOUT = 20.0
PROXY_NAME = "awg"
DEFAULT_AWG_MTU = 1280
MAX_AWG_MTU = 1420
CHAINED_AWG_MAX_MTU = 1240
CHAINED_AWG_PADDED_MAX_MTU = 1200
DEFAULT_AWG_KEEPALIVE = 25
DEFAULT_AWG_DNS = ("1.1.1.1", "8.8.8.8")
STALE_DIR_TTL_S = 3600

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


def _nonzero_awg_param(val: Any) -> bool:
    if val is None or val is False:
        return False
    s = str(val).strip().lower()
    return s not in ("", "0", "0-0", "off", "false", "no")


def _has_transport_padding(awg_or_server: Any) -> bool:
    """True when AWG transport data packets carry extra header/body/trailer padding (S4, ContentPaddingAddition, RandomTrailers)."""
    awg = awg_or_server if isinstance(awg_or_server, dict) else (getattr(awg_or_server, "awg", None) or {})
    if not awg:
        return False
    lower_map = {str(k).strip().lower(): v for k, v in awg.items()}
    if _nonzero_awg_param(lower_map.get("s4")):
        return True
    if _nonzero_awg_param(lower_map.get("contentpaddingaddition")) or _nonzero_awg_param(
        lower_map.get("content-padding-addition")
    ):
        return True
    rt = lower_map.get("randomtrailers", lower_map.get("random-trailers"))
    if rt is True or str(rt or "").strip().lower() in ("1", "on", "true", "yes"):
        return True
    return False


def _effective_mtu(server: Any, default_mtu: int = DEFAULT_AWG_MTU, *, via: str = "") -> int:
    try:
        raw = int(getattr(server, "mtu", 0) or 0)
    except (TypeError, ValueError):
        raw = 0
    if raw <= 0:
        mtu = default_mtu
    elif raw > MAX_AWG_MTU:
        log.warning("AmneziaWG: MTU %d > %d — ограничиваю до %d для защиты от фрагментации",
                    raw, MAX_AWG_MTU, MAX_AWG_MTU)
        mtu = MAX_AWG_MTU
    else:
        mtu = raw
    if str(via or "").strip():
        chained_cap = CHAINED_AWG_PADDED_MAX_MTU if _has_transport_padding(server) else CHAINED_AWG_MAX_MTU
        if mtu > chained_cap:
            mtu = chained_cap
    return mtu


def _effective_keepalive(server: Any, default_keepalive: int = DEFAULT_AWG_KEEPALIVE) -> int:
    try:
        raw = int(getattr(server, "keep_alive", 0) or 0)
    except (TypeError, ValueError):
        raw = 0
    return raw if raw > 0 else default_keepalive


def _is_ip_literal(address: str) -> bool:
    host = str(address or "").strip().strip("[]")
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _valid_ipv4_list(values: Any) -> list[str]:
    if not values:
        return []
    found: set[str] = set()
    for raw in values:
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            continue
        if isinstance(ip, ipaddress.IPv4Address) and not ip.is_unspecified:
            found.add(str(ip))
    return sorted(found)


def _resolve_server_ipv4(host: str) -> list[str]:
    """Предварительно разрешить имя сервера AWG в IPv4 через системный DNS ОС.

    На Windows системный DNS ходит в роутер LAN (исключённый из v2s-system),
    поэтому результат можно положить в ``hosts`` конфига mihomo и не зависеть
    от запросов к 1.1.1.1:53 / 8.8.8.8:53, перехватываемых System TUN.
    Никогда не бросает исключений: при ошибке возвращает ``[]``.
    """
    target = str(host or "").strip().strip("[]")
    if not target:
        return []
    try:
        infos = socket.getaddrinfo(target, None, socket.AF_INET)
    except Exception:
        return []
    raw_ips: list[str] = []
    for info in infos:
        try:
            raw_ips.append(info[4][0])
        except (IndexError, TypeError):
            continue
    return _valid_ipv4_list(raw_ips)


def _filter_dns(dns_list: list[str] | tuple[str, ...] | None, *, has_ipv6: bool) -> list[str]:
    cleaned: list[str] = []
    for raw in dns_list or []:
        item = str(raw or "").strip()
        if not item:
            continue
        if not has_ipv6 and ":" in item:
            continue
        if item not in cleaned:
            cleaned.append(item)
    return cleaned or list(DEFAULT_AWG_DNS)


def amnezia_option(awg_or_server: Any) -> dict[str, Any]:
    """Параметры awg-quick (Jc, S1, H1-H4, I1-I5, ключи 3.x) -> amnezia-wg-option mihomo.

    Принимает как словарь параметров ``awg``, так и объект ``AmneziaWGServer``.
    Опускает нулевые s1..s4, если все S == 0, H1..H4 стандартные (1..4) и нет I1..I5 / AWG 3.x;
    если при этом и jc отсутствует/0 — возвращает ``{}`` (чистый WireGuard без обфускации).
    """
    if isinstance(awg_or_server, dict):
        awg = awg_or_server
    else:
        awg = getattr(awg_or_server, "awg", None) or {}
    if not awg:
        return {}

    raw_opt: dict[str, Any] = {}
    for key, value in awg.items():
        name = _MIHOMO_KEYS.get(key, key.lower())
        if key in _BOOL_KEYS:
            raw_opt[name] = str(value).strip().lower() in ("1", "on", "true", "yes")
        elif key in _TEXT_KEYS:
            raw_opt[name] = str(value)
        else:
            raw_opt[name] = _num_or_text(value)  # число или диапазон "15-25"

    has_awg3 = bool(_AWG3_KEYS & set(awg))
    has_i = any(bool(str(raw_opt.get(k, "")).strip()) for k in ("i1", "i2", "i3", "i4", "i5"))
    all_s_zero = all(raw_opt.get(k, 0) in (0, "0", "") for k in ("s1", "s2", "s3", "s4"))
    standard_h = all(
        (k not in raw_opt) or (raw_opt[k] == idx) or (str(raw_opt[k]).strip() == str(idx))
        for idx, k in enumerate(("h1", "h2", "h3", "h4"), start=1)
    )
    jc_val = raw_opt.get("jc", 0)
    has_jc = isinstance(jc_val, int) and jc_val > 0

    if all_s_zero and standard_h and not has_i and not has_awg3:
        if not has_jc:
            return {}
        for k in ("s1", "s2", "s3", "s4"):
            raw_opt.pop(k, None)

    jmin = raw_opt.get("jmin")
    jmax = raw_opt.get("jmax")
    if isinstance(jmin, int) and isinstance(jmax, int) and jmin > jmax:
        log.warning("AmneziaWG: jmin (%d) > jmax (%d) — меняю местами", jmin, jmax)
        raw_opt["jmin"], raw_opt["jmax"] = jmax, jmin

    if has_awg3:
        raw_opt["version"] = 3
    return raw_opt


# ── прямой выход к серверу AWG мимо VPN (физический интерфейс) ─────────────

#: Настройка settings.json: "" - выключено (как раньше: UDP к серверу AWG идёт по таблице маршрутов, т.е. через
#: TUN Happ / v2s-apps, если они подняты); "auto-physical" - интерфейс маршрута по умолчанию, который является
#: настоящим адаптером (Wi-Fi / Ethernet); любое другое значение - явное имя (alias) интерфейса Windows.
#: mihomo `interface-name` привязывает UDP-сокет WireGuard к интерфейсу (IP_UNICAST_IF): мимо маршрутов TUN.
BIND_SETTING = "awg_bind_interface"
BIND_AUTO = "auto-physical"
ALLOW_TETHERING_KEY = "tun_allow_tethering_adapters"
_AUTO_ALIASES = {BIND_AUTO, "auto", "physical"}
_OFF_VALUES = {"off", "none", "0", "false", "no"}
NO_PHYSICAL = "нет физического интерфейса для AWG"
#: Свой TUN (app_tun.TUN_NAME, system_tun.TUN_NAME) и TUN Happ - по имени; остальные виртуальные - по описанию адаптера.
_VIRTUAL_ALIASES = {"v2s-apps", "v2s-system", "happ-xray"}
_VIRTUAL_DESC = re.compile(
    r"wintun|meta tunnel|happ|tunnel|\btap\b|tap-windows|wireguard|openvpn|hyper-v|vethernet|loopback|virtual|"
    r"vmware|virtualbox|vpn|npcap|bluetooth|teredo|isatap|6to4|kernel debug|wan miniport|zerotier|tailscale|"
    r"radmin|hamachi|outline|amnezia",
    re.IGNORECASE)
_IFACE_TTL_S = 15.0
_iface_cache: Optional[tuple[float, bool, str]] = None
_iface_lock = threading.Lock()

_PS_QUERY = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
    "$a=@(Get-NetAdapter -ErrorAction SilentlyContinue | "
    "Select-Object Name,InterfaceDescription,Status,ifIndex,Virtual,HardwareInterface); "
    "$r=@(Get-NetRoute -DestinationPrefix 0.0.0.0/0 -ErrorAction SilentlyContinue | ForEach-Object { "
    "[pscustomobject]@{ifIndex=$_.ifIndex;InterfaceAlias=$_.InterfaceAlias;RouteMetric=$_.RouteMetric;"
    "InterfaceMetric=(Get-NetIPInterface -InterfaceIndex $_.ifIndex -AddressFamily IPv4 "
    "-ErrorAction SilentlyContinue).InterfaceMetric} }); "
    "@{adapters=$a;routes=$r} | ConvertTo-Json -Depth 3 -Compress"
)


def bind_setting() -> str:
    """Значение настройки awg_bind_interface ("" - выключено) из settings.json рядом с программой."""
    try:
        import settings_manager
        value = settings_manager.get_setting(BIND_SETTING, "")
    except Exception:
        try:
            data = json.loads((APP_DIR / "settings.json").read_text(encoding="utf-8"))
            value = data.get(BIND_SETTING, "") if isinstance(data, dict) else ""
        except (OSError, ValueError):
            value = ""
    return str(value or "").strip()


def allow_tethering_enabled() -> bool:
    """True только если в настройках явно включена опция tun_allow_tethering_adapters (по умолчанию False)."""
    try:
        import settings_manager
        value = settings_manager.get_setting(ALLOW_TETHERING_KEY, False)
    except Exception:
        try:
            data = json.loads((APP_DIR / "settings.json").read_text(encoding="utf-8"))
            value = data.get(ALLOW_TETHERING_KEY, False) if isinstance(data, dict) else False
        except (OSError, ValueError):
            value = False
    return value is True


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _is_up(adapter: dict) -> bool:
    status = adapter.get("Status")
    return str(status).strip().lower() == "up" or status == 1      # PowerShell: "Up" (или код 1)


def is_virtual_adapter(adapter: dict, *, allow_tethering: bool = False) -> bool:
    """TUN / VPN / виртуальный адаптер: наш v2s-apps, happ-xray, Wintun, TAP, WireGuard, Hyper-V, ...
    При allow_tethering=True пропускает не-VPN виртуальные адаптеры тетеринга (PdaNet / USB RNDIS)."""
    name = str(adapter.get("Name") or adapter.get("InterfaceAlias") or "")
    if name in _VIRTUAL_ALIASES:
        return True
    if _VIRTUAL_DESC.search(str(adapter.get("InterfaceDescription") or "")) or _VIRTUAL_DESC.search(name):
        return True
    if not allow_tethering and (adapter.get("Virtual") is True or adapter.get("HardwareInterface") is False):
        return True
    return False


def parse_netinfo(text: str) -> tuple[list[dict], list[dict]]:
    """JSON из _PS_QUERY -> (адаптеры, маршруты 0.0.0.0/0). Мусор -> ([], [])."""
    text = (text or "").strip().lstrip("\ufeff")
    if not text:
        return [], []
    try:
        data = json.loads(text)
    except ValueError:
        return [], []
    if not isinstance(data, dict):
        return [], []
    adapters = [a for a in _as_list(data.get("adapters")) if isinstance(a, dict)]
    routes = [r for r in _as_list(data.get("routes")) if isinstance(r, dict)]
    return adapters, routes


def _index(item: dict) -> Optional[int]:
    try:
        return int(item.get("ifIndex"))
    except (TypeError, ValueError):
        return None


def pick_physical(adapters: list[dict], routes: list[dict], *, allow_tethering: Optional[bool] = None) -> str:
    """Физический интерфейс выхода: маршрут по умолчанию на настоящем поднятом адаптере с наименьшей метрикой,
    иначе первый поднятый физический адаптер. При allow_tethering=True и отсутствии аппаратного адаптера -
    поднятый адаптер тетеринга (PdaNet / USB RNDIS), имеющий реальный маршрут 0.0.0.0/0. "" - такого нет."""
    if allow_tethering is None:
        allow_tethering = allow_tethering_enabled()

    def metric(r: dict) -> int:
        total = 0
        for key in ("RouteMetric", "InterfaceMetric"):
            try:
                total += int(r.get(key) or 0)
            except (TypeError, ValueError):
                pass
        return total

    # Tier 1: строгие аппаратные адаптеры всегда в приоритете
    real = {
        _index(a): a
        for a in adapters
        if _index(a) is not None and _is_up(a) and not is_virtual_adapter(a, allow_tethering=False)
    }
    candidates = sorted((metric(r), _index(r)) for r in routes if _index(r) in real)
    if candidates:
        return str(real[candidates[0][1]].get("Name") or "")
    for a in real.values():                 # нет маршрута по умолчанию: первый поднятый физический адаптер
        return str(a.get("Name") or "")

    # Tier 2: только если аппаратных нет, опция включена, и у адаптера есть реальный маршрут 0.0.0.0/0
    if allow_tethering:
        tether_real = {
            _index(a): a
            for a in adapters
            if _index(a) is not None and _is_up(a) and not is_virtual_adapter(a, allow_tethering=True)
        }
        tether_candidates = sorted((metric(r), _index(r)) for r in routes if _index(r) in tether_real)
        if tether_candidates:
            return str(tether_real[tether_candidates[0][1]].get("Name") or "")
    return ""


def _query_netinfo() -> tuple[list[dict], list[dict]]:
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_QUERY],
                           capture_output=True, timeout=20, **no_window_kwargs())
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("AmneziaWG: не удалось опросить сетевые адаптеры: %s", exc)
        return [], []
    return parse_netinfo(r.stdout.decode("utf-8", "replace"))


def physical_interface(*, force: bool = False, query=None, allow_tethering: Optional[bool] = None) -> str:
    """Имя физического интерфейса выхода в интернет (Windows); кэш на _IFACE_TTL_S. Не Windows - ""."""
    global _iface_cache
    if sys.platform != "win32" and query is None:
        return ""
    eff_allow = allow_tethering_enabled() if allow_tethering is None else bool(allow_tethering)
    with _iface_lock:
        now = time.monotonic()
        if (
            not force
            and _iface_cache is not None
            and _iface_cache[1] == eff_allow
            and _iface_cache[2]
            and now - _iface_cache[0] < _IFACE_TTL_S
        ):
            return _iface_cache[2]
        alias = pick_physical(*(query or _query_netinfo)(), allow_tethering=eff_allow)
        _iface_cache = (now, eff_allow, alias)
        return alias


def invalidate_interface_cache() -> None:
    """Сбросить кэш (адаптер пропал: Wi-Fi <-> Ethernet) - следующий запрос опросит систему заново."""
    global _iface_cache
    with _iface_lock:
        _iface_cache = None


def resolve_bind_interface(setting: Optional[str] = None, *, query=None,
                           allow_tethering: Optional[bool] = None) -> str:
    """Интерфейс для `interface-name` прокси AWG по настройке. "" - не привязывать (настройка выключена или не
    Windows). Включена, а физического интерфейса нет - AmneziaWGError (без тихого отката на путь через VPN)."""
    value = bind_setting() if setting is None else str(setting or "").strip()
    if not value or value.lower() in _OFF_VALUES:
        return ""
    if sys.platform != "win32" and query is None:
        log.debug("AmneziaWG: %s=%s - только для Windows, игнорирую", BIND_SETTING, value)
        return ""
    if value.lower() in _AUTO_ALIASES:
        # Кэш живёт _IFACE_TTL_S, неудачный старт его сбрасывает (адаптер пропал: Wi-Fi <-> Ethernet)
        alias = physical_interface(query=query, allow_tethering=allow_tethering)
        if not alias:
            log.warning("AmneziaWG: %s=%s, но физический интерфейс (Wi-Fi / Ethernet) с выходом в интернет "
                        "не найден - туннель не запускаю (через VPN не пускаю)", BIND_SETTING, value)
            raise AmneziaWGError(NO_PHYSICAL)
        return alias
    # Явное имя: адаптер должен быть и быть поднят (иначе mihomo молча не смог бы отправить UDP)
    adapters, _routes = (query or _query_netinfo)()
    if adapters:
        found = next((a for a in adapters if str(a.get("Name") or "") == value), None)
        if found is None or not _is_up(found):
            log.warning("AmneziaWG: %s=%s - такого поднятого интерфейса нет", BIND_SETTING, value)
            raise AmneziaWGError(f"{NO_PHYSICAL}: интерфейс «{value}» не найден или отключён")
        eff_allow = allow_tethering_enabled() if allow_tethering is None else bool(allow_tethering)
        if is_virtual_adapter(found, allow_tethering=eff_allow):
            log.warning("AmneziaWG: %s=%s - это виртуальный/VPN-адаптер (%s)", BIND_SETTING, value,
                        found.get("InterfaceDescription") or "?")
    return value


BRIDGE_PROXY_NAME = "bridge-hop"


def build_mihomo_config(server, socks_port: int, *, host: str = "127.0.0.1", via: str = "",
                        interface: str = "", resolved_ips: Optional[list[str]] = None) -> dict[str, Any]:
    """Конфиг mihomo: один WireGuard/AmneziaWG-прокси, SOCKS5 (TCP+UDP) на socks_port, всё в него.

    via = "127.0.0.1:<порт>" (bridgeVia: мост On-Bridge или порт моста цепочки, узел-звено): к своему серверу
    AmneziaWG подключается через этот локальный SOCKS5 (dialer-proxy, UDP через UDP ASSOCIATE), а не напрямую.

    interface = имя интерфейса (resolve_bind_interface): UDP WireGuard уходит прямо через него (`interface-name`),
    мимо TUN Happ / v2s-apps. Только при прямом подключении: с via UDP идёт в локальный SOCKS (127.0.0.1), и
    привязка к Wi-Fi его бы сломала - тогда interface не применяется.

    YAML - надмножество JSON, поэтому пишем JSON: без зависимостей и без экранирования.
    """
    via = str(via or "").strip()
    proxy: dict[str, Any] = {
        "name": PROXY_NAME,
        "type": "wireguard",
        "server": server.address,
        "port": int(server.port),
        "private-key": server.secret_key,
        "public-key": server.peer_public_key,
        "udp": True,
        "mtu": _effective_mtu(server, via=via),
        "persistent-keepalive": _effective_keepalive(server),
        "allowed-ips": list(server.allowed_ips or ["0.0.0.0/0", "::/0"]),
    }
    for addr in server.local_address:
        try:
            ip = ipaddress.ip_interface(addr.strip()).ip
        except ValueError:
            continue
        key = "ipv6" if ip.version == 6 else "ip"
        proxy.setdefault(key, str(ip))
    has_ipv6 = "ipv6" in proxy
    if server.preshared_key:
        proxy["pre-shared-key"] = server.preshared_key
    if server.reserved:
        proxy["reserved"] = list(server.reserved)
    # Имена из SOCKS5-запросов разрешаются внутри туннеля; отбрасываем IPv6 DNS, если нет IPv6-адреса.
    proxy["remote-dns-resolve"] = True
    proxy["dns"] = _filter_dns(getattr(server, "dns", None), has_ipv6=has_ipv6)
    opt = amnezia_option(server)
    if opt:
        proxy["amnezia-wg-option"] = opt
    proxies = [proxy]
    if via:
        v_host, _, v_port = via.rpartition(":")
        proxy["dialer-proxy"] = BRIDGE_PROXY_NAME
        proxies.append({"name": BRIDGE_PROXY_NAME, "type": "socks5", "server": v_host or "127.0.0.1",
                        "port": int(v_port), "udp": True})
    elif interface:
        proxy["interface-name"] = str(interface)

    cfg: dict[str, Any] = {
        "socks-port": int(socks_port),
        "bind-address": host,
        "allow-lan": False,
        "ipv6": has_ipv6,
        "mode": "rule",
        "log-level": "info",
        "geo-auto-update": False,
        "profile": {"store-selected": False, "store-fake-ip": False},
        "proxies": proxies,
        "rules": [f"MATCH,{PROXY_NAME}"],
    }
    if not _is_ip_literal(server.address):
        cfg["dns"] = {
            "enable": True,
            "enhanced-mode": "normal",
            "use-hosts": True,
            "use-system-hosts": True,
            "nameserver": list(DEFAULT_AWG_DNS),
        }
        valid_ips = _valid_ipv4_list(resolved_ips)
        server_host = str(server.address or "").strip().lower()
        if valid_ips and server_host:
            cfg["hosts"] = {server_host: valid_ips}
    return cfg


def _free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


# ── туннель ─────────────────────────────────────────────────

class AmneziaWGTunnel:
    """Процесс mihomo с AmneziaWG и SOCKS5 (TCP+UDP) на свободном локальном порту."""

    engine = "mihomo"

    def __init__(self, server, listen_port: int = 0, *, runtime_dir: Path | None = None, exe: str = "",
                 timeout: float = START_TIMEOUT, via: str = "", bind_interface: Optional[str] = None,
                 log: Any = None):
        self.server = server
        self.listen_port = int(listen_port or 0)
        self.via = str(via or "").strip()
        #: None - по настройке awg_bind_interface; "" - не привязывать; иначе значение как в настройке
        self.bind_interface = bind_interface
        self.interface = ""
        self.runtime_dir = Path(runtime_dir or (APP_DIR / "runtime"))
        self.exe = exe
        self.timeout = timeout
        self.host = "127.0.0.1"
        self.port = self.listen_port
        self.config_path: Optional[Path] = None
        self.work_dir: Optional[Path] = None
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._reader: Optional[asyncio.Task] = None
        self._tail: deque[str] = deque(maxlen=40)
        self._custom_log = log

    @property
    def local_port(self) -> int:
        return self.port

    @property
    def bind_interface_used(self) -> str:
        return self.interface

    async def start(self) -> int:
        """Запустить mihomo и дождаться его SOCKS5. Возвращает порт."""
        loop = asyncio.get_running_loop()
        exe = Path(self.exe) if self.exe else await loop.run_in_executor(None, ensure_mihomo)
        self.interface = ""
        if not self.via:      # с мостом UDP идёт в локальный SOCKS - привязка к интерфейсу не нужна
            self.interface = await loop.run_in_executor(None, resolve_bind_interface, self.bind_interface)
        self.port = self.listen_port if self.listen_port > 0 else _free_port(self.host)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self._sweep_stale_configs()
        # Своя папка на каждый процесс: mihomo держит в ней cache.db под блокировкой
        self.work_dir = self.runtime_dir / f"mihomo-awg-{os.getpid()}"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.runtime_dir / f"amneziawg-{os.getpid()}-{self.port}.yaml"
        resolved_ips: Optional[list[str]] = None
        if not _is_ip_literal(self.server.address):
            resolved_ips = await loop.run_in_executor(None, _resolve_server_ipv4, self.server.address)
            if resolved_ips:
                log.info("AmneziaWG: pre-resolved %s -> %s", self.server.address, ", ".join(resolved_ips))
        data = build_mihomo_config(
            self.server, self.port, host=self.host, via=self.via, interface=self.interface,
            resolved_ips=resolved_ips,
        )
        self.config_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info("AmneziaWG: %s:%s через %s, SOCKS5 %s:%d (TCP+UDP), %s",
                 self.server.address, self.server.port, exe.name, self.host, self.port, self._route())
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
        try:
            self._reader = asyncio.ensure_future(self._pump())
            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                if self._proc.returncode is not None:
                    await asyncio.sleep(0.2)  # дочитать последние строки лога
                    code = self._proc.returncode
                    self._log_problems()
                    raise AmneziaWGError(f"mihomo завершился (код {code}): {self._diagnose()}")
                if await _port_accepts(self.host, self.port):
                    # Конфиг прочитан: файл с закрытым ключом больше не нужен, а taskkill /F из GUI
                    # не дал бы удалить его в stop().
                    self._cleanup_config()
                    self.server.local_socks_port = self.port
                    return self.port
                await asyncio.sleep(0.2)
            self._log_problems()
            raise AmneziaWGError(f"mihomo не открыл SOCKS5 за {self.timeout:.0f} с: {self._diagnose()}")
        except BaseException:
            await self.stop()
            raise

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
        # Папки прокси, убитых taskkill /F (stop() не успел их убрать) — убираем старше 1 ч, заблокированные пропускаем
        for old in self.runtime_dir.glob("mihomo-awg-*"):
            with contextlib.suppress(OSError):
                if old.is_dir() and time.time() - old.stat().st_mtime > STALE_DIR_TTL_S:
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

    def _route(self) -> str:
        if self.via:
            return f"к серверу через мост {self.via}"
        if self.interface:
            return f"к серверу напрямую через интерфейс «{self.interface}» (мимо VPN/TUN)"
        return "к серверу по таблице маршрутов"

    def _log_problems(self) -> None:
        """Старт не удался: предупреждения / ошибки mihomo одной строкой вместе с путём к серверу - для разбора."""
        bad = mihomo_problems(self._tail)
        if self.interface:
            invalidate_interface_cache()      # к следующему старту опросить адаптеры заново
        log.warning("AmneziaWG: старт %s:%s не удался (%s); mihomo: %s", self.server.address, self.server.port,
                    self._route(), " | ".join(bad[-5:]) if bad else "предупреждений нет")

    def _diagnose(self) -> str:
        lines = [ln for ln in self._tail if ln.strip()]
        bad = [ln for ln in lines if "level=error" in ln or "level=fatal" in ln]
        return (bad or lines or ["нет вывода"])[-1]


def mihomo_problems(lines) -> list[str]:
    """Строки лога mihomo уровня warning / error / fatal (диагностика старта)."""
    return [str(ln).strip() for ln in lines
            if ln and ("level=warning" in ln or "level=error" in ln or "level=fatal" in ln)]


async def _port_accepts(host: str, port: int) -> bool:
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1.0)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return True
