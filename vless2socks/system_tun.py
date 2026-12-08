"""Системный TUN (главный узел): весь IPv4 трафик ПК - в главный узел vless2socks.

Решение пользователя 16.11.2026 (build/system_tun_brief.md): свой «Happ» внутри vless2socks. mihomo (тот же
бинарник, что у AmneziaWG и TUN для приложений) поднимает адаптер ``v2s-system``:

* auto-route на весь IPv4 (0.0.0.0/1 + 128.0.0.0/1, как Happ); TUN для приложений (``v2s-apps``, четыре /2) уже
  его маршрутов и при совместной работе по-прежнему забирает свои программы первым;
* ``MATCH`` -> единственный прокси ``v2s-main`` = SOCKS5 127.0.0.1:<порт главного узла> (с UDP);
* DIRECT (``v2s-direct``) - только через физический интерфейс (``interface-name``), иначе петля через свой же TUN:
  частные сети / LAN и программы из ``direct_programs`` (PROCESS-PATH - полные пути, не имена: имя xray.exe
  совпало бы и с чужими xray);
* главный узел не отвечает - трафик НЕ уходит мимо него (killswitch, как у цепочек): соединения ждут/рвутся,
  в status() видно, что SOCKS главного узла не слушает;
* DNS: dns-hijack в TUN, без fake-ip (redir-host), запросы - DoH через главный узел; имена серверов прямых узлов
  с уже известными адресами (``direct_hosts``) - раздел ``hosts`` (ответ без сети: под StrictFirewall LeakGuard у
  mihomo нет правила на DoH напрямую, и через ~60 с главный узел терял выход); домены без адресов
  (``direct_domains``) - DoH напрямую через физический интерфейс (запасной путь: иначе на холодном старте узел не
  смог бы найти свой сервер - DNS шёл бы через ещё не поднятый узел);
* смена адресов серверов - reload(): новый конфиг уходит работающему mihomo через external-controller
  (127.0.0.1, со случайным секретом), без перезапуска помощника и без нового запроса UAC.

Запуск с правами администратора - тем же помощником PowerShell, что у TUN для приложений (app_tun.HELPER_PS1,
через UAC ``runas``), но в своей папке runtime/system-tun: свой status.json, stop-файл, лог и рабочая папка
mihomo, поэтому два TUN друг другу не мешают. Помощник гасит mihomo по файлу ``stop``, при закрытии vless2socks
(PID родителя) и когда пропал физический интерфейс выхода.

Для LeakGuard - runtime/system_tun.json (write_leakguard_state, атомарно).
"""

from __future__ import annotations

import ctypes
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from .app_tun import (AppRule, FALLBACK_INTERVAL, FALLBACK_URL, HEARTBEAT_STALE, HELPER_PS1, STARTING_STALE,
                      TrafficReport, parse_apps, parse_traffic)
from .logging_setup import get_logger
from .paths import APP_DIR

log = get_logger("system_tun")

__all__ = ["SystemTunSpec", "SystemTunError", "SystemTunManager", "TUN_NAME", "TUN_MTU", "TUN_MTU_SAFE",
           "TUN_MTU_DUAL_AWG", "QUIC_REJECT_RULE", "MAIN_PROXY",
           "MAIN_PRIMARY_PROXY", "DIRECT_PROXY", "MAIN_FALLBACK_URL", "MAIN_FALLBACK_INTERVAL",
           "MAIN_FALLBACK_TIMEOUT", "RELOAD_HOSTS_COOLDOWN_S",
           "ERR_NO_EGRESS", "NO_EGRESS_ERROR_PREFIX", "is_no_egress_error",
           "detect_conflicting_tuns", "format_conflict_warning",
           "build_config", "start", "stop", "status", "reload", "wait_started", "write_leakguard_state", "leakguard_state_path",
           "manager", "runtime_dir"]

TUN_NAME = "v2s-system"
TUN_MTU = 1500
#: Безопасный MTU для одиночного AWG/VLESS в TUN (избегает фрагментации) и для dual_awg_dual_awg (двойной AWG overhead)
TUN_MTU_SAFE = 1360
TUN_MTU_DUAL_AWG = 1280
#: Блокировка QUIC (UDP :443): браузеры мгновенно переходят на TCP/TLS вместо зависания в двойном UDP-туннеле
QUIC_REJECT_RULE = "AND,((NETWORK,UDP),(DST-PORT,443)),REJECT"
ERR_NO_EGRESS = "no_egress"
NO_EGRESS_ERROR_PREFIX = "не найден физический интерфейс (Wi-Fi / Ethernet) с выходом в интернет"
TUN_FAKE_RANGE = "198.19.0.1/16"  # адрес TUN = первые /30 этого диапазона (mihomo берёт его из dns.fake-ip-range)
#: Имена прокси в конфиге mihomo (не "out"/"socks-<port>" app_tun - чтобы логи двух TUN не путались)
MAIN_PROXY = "v2s-main"
MAIN_PRIMARY_PROXY = "v2s-main-primary"
DIRECT_PROXY = "v2s-direct"
MAIN_FALLBACK_URL = "http://www.gstatic.com/generate_204"
MAIN_FALLBACK_INTERVAL = 10
MAIN_FALLBACK_TIMEOUT = 3000
#: Весь IPv4 двумя /1 - как Happ. TUN для приложений (четыре /2) уже и при совместной работе выигрывает.
ROUTES = ("0.0.0.0/1", "128.0.0.0/1")
#: Частные сети / LAN / служебные диапазоны: не в TUN (route-exclude) и, если всё же попали, - DIRECT.
LAN_NETS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",
            "127.0.0.0/8", "224.0.0.0/4", "255.255.255.255/32")
#: DoH по IP (без начального резолва); через главный узел - для всех, напрямую - для доменов главного узла.
DOH_MAIN = ("https://1.1.1.1/dns-query", "https://8.8.8.8/dns-query")
DOH_DIRECT = ("https://1.1.1.1/dns-query", "https://77.88.8.8/dns-query")
#: Если помощник не ответил статусом за столько секунд после runas - UAC не подтверждён / не запустился.
START_WAIT = 30.0
#: reload(): таймаут запроса к external-controller mihomo (вся функция - не дольше ~6 с)
RELOAD_TIMEOUT = 5.0
#: reload(): минимальный интервал между горячими перезагрузками mihomo, когда изменился ТОЛЬКО раздел direct_hosts
RELOAD_HOSTS_COOLDOWN_S = 15.0
LEAKGUARD_FILE = "system_tun.json"
_REPLACE_TRIES = 10
_REPLACE_PAUSE = 0.05


class SystemTunError(RuntimeError):
    """Системный TUN не включился; текст - для пользователя."""


@dataclass
class SystemTunSpec:
    socks_port: int                                             # служебный сокет главного узла
    tun_name: str = TUN_NAME
    #: полные пути exe, идущие DIRECT через физ. интерфейс (xray/mihomo главного узла, AWG)
    direct_programs: list[str] = field(default_factory=list)
    egress: str = ""                                            # физический интерфейс ('' = автоопределение)
    #: домены серверов главного узла (pool): их DNS - напрямую, а не через сам главный узел
    direct_domains: list[str] = field(default_factory=list)
    #: имя сервера прямого узла -> его IPv4, уже известные хосту: раздел hosts mihomo (ответ без запроса в сеть)
    direct_hosts: dict[str, list[str]] = field(default_factory=dict)
    #: external-controller mihomo на 127.0.0.1 - для reload() без перезапуска (0 = не включать; start() выбирает сам)
    controller_port: int = 0
    controller_secret: str = ""
    #: правила мода "Приложения" (PROCESS-NAME -> локальный SOCKS5 / группа fallback), выполняются в едином TUN
    app_rules: list[AppRule] = field(default_factory=list)
    #: резервные локальные SOCKS5-порты (Р1 / Р2 / Главный узел 2) для fallback-группы v2s-main
    fallback_ports: list[int] = field(default_factory=list)
    #: внешние IPv4-адреса серверов прямых/пуловых узлов -> IP-CIDR,<ip>/32,v2s-direct (защита от петли xray.exe/pythonw.exe)
    direct_server_ips: list[str] = field(default_factory=list)
    #: MTU адаптера TUN (0 -> TUN_MTU; для AWG рекомендуется 1360, для dual_awg_dual_awg — 1280)
    mtu: int = 0
    #: резать QUIC (UDP :443 -> REJECT), чтобы браузеры не зависали на двойной UDP-инкапсуляции
    block_quic: bool = False


# ── конфиг ──────────────────────────────────────────────────────────────────────────────────────────────────

def _program_paths(programs: list[str]) -> list[str]:
    """Полные пути для PROCESS-PATH: без кавычек, нормализованы, без дублей (без учёта регистра). Путь с запятой
    сломал бы строку правила mihomo - пропускается; относительный путь (просто имя) - тоже: совпал бы с чужими."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in programs or []:
        p = str(raw or "").strip().strip('"').strip()
        if not p:
            continue
        if any(c in p for c in ",\r\n") or not os.path.isabs(p):
            log.warning("системный TUN: программа %r пропущена (нужен полный путь без запятых)", p)
            continue
        p = os.path.normpath(p)
        if p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


def _domains(domains: list[str]) -> list[str]:
    out: list[str] = []
    for raw in domains or []:
        d = str(raw or "").strip().strip(".").lower()
        if not d or any(c in d for c in ",: /\\'\"") or _is_ip(d):
            continue
        if d not in out:
            out.append(d)
    return out


def _hosts(hosts: Any) -> dict[str, list[str]]:
    """direct_hosts -> раздел hosts mihomo: имя в нижнем регистре без точки в конце, только IPv4 (строгая запись
    a.b.c.d), без повторов, по возрастанию. Имя-IP-адрес, имя без единого годного адреса, мусор - пропускаются."""
    if not isinstance(hosts, dict):
        return {}
    acc: dict[str, set[ipaddress.IPv4Address]] = {}
    for raw_name, raw_ips in hosts.items():
        name = (_domains([raw_name]) or [""])[0]
        if not name:
            continue
        if not isinstance(raw_ips, (list, tuple, set, frozenset)):
            raw_ips = [raw_ips]
        for raw in raw_ips:
            if not isinstance(raw, str):
                continue
            try:
                ip = ipaddress.IPv4Address(raw.strip())
            except ValueError:
                continue
            if not ip.is_unspecified:
                acc.setdefault(name, set()).add(ip)
    return {name: [str(ip) for ip in sorted(acc[name])] for name in sorted(acc)}


def _is_ip(text: str) -> bool:
    try:
        socket.inet_aton(text)
        return text.count(".") == 3
    except OSError:
        return False


def _server_ips(ips: Any) -> list[str]:
    """Валидные публичные IPv4-адреса прямых серверов (без LAN/loopback/мусора), по возрастанию."""
    if not isinstance(ips, (list, tuple, set, frozenset)):
        return []
    lan_nets = [ipaddress.IPv4Network(n) for n in LAN_NETS]
    acc: set[ipaddress.IPv4Address] = set()
    for raw in ips:
        if not isinstance(raw, str):
            continue
        text = raw.strip().strip("[]")
        if "/" in text:
            text = text.split("/", 1)[0].strip()
        try:
            ip = ipaddress.IPv4Address(text)
        except ValueError:
            continue
        if ip.is_unspecified or any(ip in net for net in lan_nets):
            continue
        acc.add(ip)
    return [str(ip) for ip in sorted(acc)]


def _effective_mtu(mtu: Any) -> int:
    """MTU адаптера TUN: явное значение 1200..1500, иначе TUN_MTU (обратная совместимость)."""
    if isinstance(mtu, bool):
        return TUN_MTU
    try:
        val = int(mtu or 0)
    except (TypeError, ValueError):
        return TUN_MTU
    return val if 1200 <= val <= 1500 else TUN_MTU


_FOREIGN_TUN_HINTS = (
    "happ", "wintun", "sing-tun", "singbox", "sing-box", "nekoray", "hiddify",
    "amneziavpn", "clash", "mihomo", "meta tunnel", "wireguard", "tun2socks", "utun",
)


def detect_conflicting_tuns(*, own_names: Any = None, query: Any = None) -> list[dict[str, Any]]:
    """Найти активные сторонние VPN/TUN-адаптеры (например, happ-xray), которые конфликтуют с v2s-system
    по маршрутам или WFP DNS-фильтрам. Безопасна на любой ОС, никогда не бросает исключений."""
    if sys.platform != "win32" and query is None:
        return []
    own = {str(x).strip().lower() for x in (own_names or (TUN_NAME, "v2s-apps")) if str(x).strip()}
    try:
        if query is not None:
            adapters, _routes = query()
        else:
            from .amneziawg import _query_netinfo
            adapters, _routes = _query_netinfo()
    except Exception:  # noqa: BLE001
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in adapters or ():
        if not isinstance(a, dict):
            continue
        status = str(a.get("Status") or "").strip().lower()
        if status and status != "up":
            continue
        name = str(a.get("Name") or "").strip()
        desc = str(a.get("InterfaceDescription") or "").strip()
        low_n, low_d = name.lower(), desc.lower()
        if not name or low_n in own or low_n in seen:
            continue
        if any(h in low_n or h in low_d for h in _FOREIGN_TUN_HINTS):
            seen.add(low_n)
            wfp_dns_risk = "happ" in low_n or "happ" in low_d
            out.append({"name": name, "description": desc, "wfp_dns_risk": wfp_dns_risk})
    return out


def format_conflict_warning(conflicts: Any) -> str:
    """Человекочитаемое предупреждение о стороннем активном TUN (особенно Happ с WFP DNS Protection)."""
    items = [c for c in (conflicts or ()) if isinstance(c, dict) and c.get("name")]
    if not items:
        return ""
    happ = next((c for c in items if c.get("wfp_dns_risk")), None)
    if happ:
        desc = f" ({happ['description']})" if happ.get("description") else ""
        return (
            f"Активен сторонний TUN «{happ['name']}»{desc} — его WFP-фильтры DNS Protection "
            f"блокируют DNS v2s-system (198.19.0.2). Отключите Happ для работы Системного TUN."
        )
    names = ", ".join(str(c["name"]) for c in items[:3])
    return f"Обнаружен активный сторонний VPN/TUN ({names}) — возможен конфликт маршрутов и DNS с v2s-system."


def _fallback_ports(ports: Any, primary_port: int) -> list[int]:
    """Уникальные валидные резервные локальные порты (1..65535), отличные от порта главного узла."""
    out: list[int] = []
    if not isinstance(ports, (list, tuple, set)):
        return out
    for raw in ports:
        if isinstance(raw, bool):
            continue
        try:
            p = int(raw)
        except (TypeError, ValueError):
            continue
        if 0 < p < 65536 and p != primary_port and p not in out:
            out.append(p)
    return out


def _is_hosts_only_change(old_cfg: Any, new_cfg: dict[str, Any]) -> bool:
    """True, если между старым и новым конфигом изменился только непустой раздел hosts (и вытекающее из него
    исключение уже разрешённых имён из dns.nameserver-policy), а прокси, fallback-группы, правила и TUN те же."""
    if not isinstance(old_cfg, dict) or not isinstance(new_cfg, dict):
        return False
    new_hosts = new_cfg.get("hosts")
    if not isinstance(new_hosts, dict) or not new_hosts:
        return False
    old_hosts = old_cfg.get("hosts") if isinstance(old_cfg.get("hosts"), dict) else {}
    if old_hosts == new_hosts:
        return False
    for key in ("proxies", "proxy-groups", "rules", "tun", "external-controller", "secret", "mode"):
        if old_cfg.get(key) != new_cfg.get(key):
            return False
    old_dns = dict(old_cfg.get("dns") or {}) if isinstance(old_cfg.get("dns"), dict) else {}
    new_dns = dict(new_cfg.get("dns") or {}) if isinstance(new_cfg.get("dns"), dict) else {}
    old_pol = old_dns.pop("nameserver-policy", None) or {}
    new_pol = new_dns.pop("nameserver-policy", None) or {}
    if old_dns != new_dns:
        return False
    old_known = set(old_hosts) | {k[2:] if k.startswith("+.") else k for k in old_pol}
    new_pol_names = {k[2:] if k.startswith("+.") else k for k in new_pol}
    if not new_pol_names.issubset(old_known):
        return False
    return True


def build_config(spec: SystemTunSpec) -> dict[str, Any]:
    """Конфиг mihomo системного TUN (чистая функция; пишется в config.yaml как JSON - подмножество YAML)."""
    port = int(spec.socks_port)
    if not 0 < port < 65536:
        raise ValueError(f"неверный порт главного узла: {spec.socks_port}")
    tun_name = str(spec.tun_name or TUN_NAME).strip() or TUN_NAME
    egress = str(spec.egress or "").strip()

    direct: dict[str, Any] = {"name": DIRECT_PROXY, "type": "direct", "udp": True}
    if egress:
        # Иначе "прямой" трафик ушёл бы в наш же TUN (петля)
        direct["interface-name"] = egress
    fb_ports = _fallback_ports(spec.fallback_ports, port)
    groups: list[dict[str, Any]] = []
    seen_groups: set[str] = set()
    if fb_ports:
        fb_names = [f"{MAIN_PROXY}-fb-{idx}" for idx in range(1, len(fb_ports) + 1)]
        proxies = [
            {"name": MAIN_PRIMARY_PROXY, "type": "socks5", "server": "127.0.0.1", "port": port, "udp": True},
            *[
                {"name": fname, "type": "socks5", "server": "127.0.0.1", "port": fp, "udp": True}
                for fname, fp in zip(fb_names, fb_ports)
            ],
            direct,
        ]
        seen_proxies = {MAIN_PROXY, MAIN_PRIMARY_PROXY, DIRECT_PROXY, *fb_names}
        seen_groups.add(MAIN_PROXY)
        groups.append({
            "name": MAIN_PROXY,
            "type": "fallback",
            "proxies": [MAIN_PRIMARY_PROXY, *fb_names],
            "url": MAIN_FALLBACK_URL,
            "interval": MAIN_FALLBACK_INTERVAL,
            "timeout": MAIN_FALLBACK_TIMEOUT,
            "lazy": False,
        })
    else:
        proxies = [
            {"name": MAIN_PROXY, "type": "socks5", "server": "127.0.0.1", "port": port, "udp": True},
            direct,
        ]
        seen_proxies = {MAIN_PROXY, DIRECT_PROXY}
    app_lines: list[str] = []
    seen_apps: set[str] = set()
    for rule in spec.app_rules or []:
        apps = parse_apps(getattr(rule, "apps", ()))
        if not apps:
            continue
        raw_ports = getattr(rule, "ports", None) or ([getattr(rule, "port", 0)] if getattr(rule, "port", 0) else [])
        host = str(getattr(rule, "host", "127.0.0.1") or "127.0.0.1").strip() or "127.0.0.1"
        names: list[str] = []
        valid_ports: list[int] = []
        for raw_p in raw_ports:
            try:
                p = int(raw_p)
            except (TypeError, ValueError):
                continue
            if not 0 < p < 65536:
                continue
            pname = f"socks-{p}"
            if pname not in names:
                names.append(pname)
                valid_ports.append(p)
            if pname not in seen_proxies:
                seen_proxies.add(pname)
                proxies.append({"name": pname, "type": "socks5", "server": host, "port": p, "udp": True})
        if not names:
            continue
        if len(names) > 1:
            grp = str(getattr(rule, "group", "") or "").strip()
            target = f"app-{grp or valid_ports[0]}"
            if target not in seen_groups and target not in seen_proxies:
                seen_groups.add(target)
                groups.append({
                    "name": target,
                    "type": "fallback",
                    "proxies": names,
                    "url": FALLBACK_URL,
                    "interval": FALLBACK_INTERVAL,
                    "lazy": False,
                })
        else:
            target = names[0]
        for app in apps:
            key = app.lower()
            if key in seen_apps:
                continue
            seen_apps.add(key)
            app_lines.append(f"PROCESS-NAME,{app},{target}")
    rules = [f"IP-CIDR,{net},{DIRECT_PROXY},no-resolve" for net in LAN_NETS]
    rules += [f"IP-CIDR,{ip}/32,{DIRECT_PROXY},no-resolve" for ip in _server_ips(spec.direct_server_ips)]
    rules += [f"PROCESS-PATH,{p},{DIRECT_PROXY}" for p in _program_paths(spec.direct_programs)]
    rules += app_lines
    if spec.block_quic:
        rules.append(QUIC_REJECT_RULE)
    rules.append(f"MATCH,{MAIN_PROXY}")

    dns: dict[str, Any] = {
        "enable": True,
        "ipv6": False,
        "enhanced-mode": "redir-host",           # без fake-ip: программы видят настоящие адреса
        # не для fake-ip: из этого диапазона mihomo берёт адрес адаптера TUN (ключ tun.inet4-address в 1.19 не
        # читается). По умолчанию 198.18.0.1/30 - он занят app-TUN (v2s-apps), второй адаптер с тем же адресом не
        # поднимается: "set ipv4 address: The object already exists" (16.11.2026)
        "fake-ip-range": TUN_FAKE_RANGE,
        "use-hosts": True,
        "use-system-hosts": True,
        "nameserver": [f"{u}#{MAIN_PROXY}" for u in DOH_MAIN],
        # адрес прокси - 127.0.0.1, но mihomo требует резолвер для серверов прокси - напрямую
        "proxy-server-nameserver": [f"{u}#{DIRECT_PROXY}" for u in DOH_DIRECT],
    }
    # Имена с известными адресами - в hosts (dns.use-hosts: ответ сразу, без сети; mihomo 1.19: config.parseHosts
    # принимает список IP, dns.withHosts стоит первым в цепочке и в redir-host). DoH напрямую под StrictFirewall
    # LeakGuard не проходит (у mihomo.exe нет правила на 1.1.1.1 / 77.88.8.8) - имена серверов прямых узлов
    # переставали находиться, и главный узел терял выход.
    hosts = _hosts(spec.direct_hosts)
    # Имена без адресов - прежний запасной путь: DoH напрямую (работает без StrictFirewall). hosts - точное имя,
    # политика - с поддоменами ("+."); для имени из hosts политика не пишется: до резолвера запрос не доходит.
    domains = [d for d in _domains(spec.direct_domains) if d not in hosts]
    if domains:
        direct_ns = [f"{u}#{DIRECT_PROXY}" for u in DOH_DIRECT]
        dns["nameserver-policy"] = {f"+.{d}": list(direct_ns) for d in domains}

    extra: dict[str, Any] = {}
    if hosts:
        extra["hosts"] = hosts
    cport, secret = _controller(spec)
    if cport:
        # только 127.0.0.1 и только с секретом: иначе конфиг повышенного mihomo поменяла бы любая программа
        extra["external-controller"] = f"127.0.0.1:{cport}"
        extra["secret"] = secret

    cfg: dict[str, Any] = {
        **extra,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": False,
        "find-process-mode": "strict",
        "geo-auto-update": False,
        "profile": {"store-selected": False, "store-fake-ip": False},
        "tun": {
            "enable": True,
            "stack": "mixed",
            "device": tun_name,
            "auto-route": True,
            # Выход задан явно (физический интерфейс): автоопределение могло бы выбрать v2s-apps / happ-xray
            "auto-detect-interface": not egress,
            # strict-route выключен: на Windows он ставит свои WFP-фильтры (блок DNS мимо TUN), которые
            # пересекаются с LeakGuard и при падении главного узла оставили бы ПК без DNS даже в LAN
            "strict-route": False,
            "dns-hijack": ["any:53", "tcp://any:53"],
            "route-address": list(ROUTES),
            "route-exclude-address": [n for n in LAN_NETS if not n.startswith("127.")],
            "mtu": _effective_mtu(spec.mtu),
        },
        "dns": dns,
        "proxies": proxies,
        "rules": rules,
    }
    if groups:
        cfg["proxy-groups"] = groups
    return cfg


def _controller(spec: SystemTunSpec) -> tuple[int, str]:
    """(порт, секрет) external-controller либо (0, ""): без секрета или с неверным портом контроллер не включается."""
    try:
        port = int(spec.controller_port or 0)
    except (TypeError, ValueError):
        port = 0
    secret = str(spec.controller_secret or "").strip()
    if not 0 < port < 65536 or not secret:
        return 0, ""
    return port, secret


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_put(url: str, body: bytes, headers: dict[str, str], timeout: float) -> tuple[int, str]:
    """PUT без прокси (в окружении могут быть *_PROXY) -> (код ответа, начало тела). Нет соединения - OSError."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=body, headers=headers, method="PUT")
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        with exc:
            return int(exc.code), exc.read(2000).decode("utf-8", "replace")


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


# ── LeakGuard: runtime/system_tun.json ─────────────────────────────────────────────────────────────────────

_write_lock = threading.Lock()


def leakguard_state_path(root: Path | None = None) -> Path:
    return Path(root or APP_DIR) / "runtime" / LEAKGUARD_FILE


def _same_state(path: Path, state: dict) -> bool:
    """Файл уже содержит это же состояние (без учёта "updated") - не трогаем, вотчер LeakGuard не дёргается зря."""
    try:
        old = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(old, dict):
        return False
    strip = lambda d: {k: v for k, v in d.items() if k != "updated"}  # noqa: E731
    return strip(old) == strip(state)


def write_leakguard_state(state: dict, path: Path | None = None, *, force: bool = False) -> None:
    """Атомарно записать runtime/system_tun.json для LeakGuard (формат - build/system_tun_brief.md п.6).

    Дописывает "version": 1 и "updated" (ISO с часовым поясом), если их нет. Временный файл рядом + os.replace;
    PermissionError (WinError 5: LeakGuard как раз читает файл) - повтор. Без изменений (кроме "updated") и без
    force - файл не переписывается."""
    if not isinstance(state, dict):
        raise TypeError("state должен быть dict")
    data = dict(state)
    data.setdefault("version", 1)
    data["updated"] = state.get("updated") or datetime.now().astimezone().isoformat(timespec="seconds")
    path = Path(path) if path else leakguard_state_path()
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    with _write_lock:
        if not force and _same_state(path, data):
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            for attempt in range(_REPLACE_TRIES):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == _REPLACE_TRIES - 1:
                        raise
                    time.sleep(_REPLACE_PAUSE * (attempt + 1))
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass


# ── запуск / статус ─────────────────────────────────────────────────────────────────────────────────────────

def runtime_dir() -> Path:
    return APP_DIR / "runtime" / "system-tun"


def _socks_alive(port: int, timeout: float = 0.3) -> bool:
    if not port:
        return False
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def is_no_egress_error(st: Any) -> bool:
    """True, если status() остановился исключительно из-за отсутствия физического интерфейса (Wi-Fi / Ethernet)
    до вызова UAC — это временное состояние старта ОС / оффлайна, которое не должно сжигать лимит попыток UAC."""
    if not isinstance(st, dict):
        return False
    if str(st.get("error_code") or "") == ERR_NO_EGRESS:
        return True
    err = str(st.get("error") or "")
    return err.startswith(NO_EGRESS_ERROR_PREFIX)


class SystemTunManager:
    """Один системный TUN на процесс. Всё (config.yaml, helper.ps1, status.json, stop, spec.json, лог, work/) -
    в своей папке runtime/system-tun, не в runtime/app-tun."""

    def __init__(self, base_dir: Path | None = None, exe: str = "",
                 clock: Callable[[], float] = time.monotonic):
        self.dir = Path(base_dir or runtime_dir())
        self.exe = exe
        self.error = ""
        self.error_code = ""
        self._error_at = 0.0
        self._starting_since = 0.0
        self._clock: Callable[[], float] = clock
        self._last_reload_at: float = -1e9
        self._reload_deferred: bool = False
        self._conflict_cache: tuple[float, list[dict[str, Any]]] = (-1e9, [])
        #: подменяется в тестах: (url, body, headers, timeout) -> (код ответа, текст)
        self.http_put: Callable[[str, bytes, dict[str, str], float], tuple[int, str]] = _http_put
        self._reload_lock = threading.Lock()

    # ── состояние ──
    def _read(self, name: str) -> dict:
        try:
            data = json.loads((self.dir / name).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def status(self, *, probe: bool = True) -> dict[str, Any]:
        """{"running", "state" (running|starting|stopped), "tun", "socks_port", "egress", "error", "since", "pid",
        "socks_alive"} по status.json помощника (раз в секунду) и spec.json последнего запуска."""
        data = self._read("status.json")
        spec = self._read("spec.json")
        ts = float(data.get("ts") or 0) / 1000
        state, msg, pid = str(data.get("state") or "stopped"), str(data.get("msg") or ""), int(data.get("pid") or 0)
        now = time.time()
        if state == "running" and now - ts > HEARTBEAT_STALE:
            state, msg, pid = "stopped", "помощник TUN не отвечает", 0
        elif state == "starting" and now - ts > STARTING_STALE:
            state, msg, pid = "stopped", "помощник TUN не отвечает (запуск прервался)", 0
        if state != "running" and self._starting_since and ts < self._starting_since:
            # свежего статуса ещё нет: пользователь отвечает на UAC или mihomo поднимает адаптер
            if now - self._starting_since < START_WAIT:
                state, msg = "starting", "ждём подтверждения UAC и запуска TUN"
            else:
                state, msg = "stopped", f"TUN не запустился за {int(START_WAIT)} с (UAC не подтверждён?)"
        if state == "running":
            self._starting_since = 0.0
            self.error = ""
            self.error_code = ""
            self._error_at = 0.0
        if state == "stopped":
            if self.error and self._error_at >= ts:
                error = self.error
                error_code = self.error_code
            else:
                error = msg or self.error
                error_code = "" if msg else self.error_code
        else:
            error = ""
            error_code = ""
        port = int(spec.get("socks_port") or 0)
        running = state == "running"
        tun_name_cur = str(spec.get("tun_name") or TUN_NAME)
        conflicts: list[dict[str, Any]] = []
        if running and probe:
            now_m = self._clock()
            if now_m - self._conflict_cache[0] >= 5.0:
                self._conflict_cache = (now_m, detect_conflicting_tuns(own_names=(tun_name_cur, "v2s-apps")))
            conflicts = list(self._conflict_cache[1])
        return {
            "running": running,
            "state": state,
            "tun": tun_name_cur,
            "socks_port": port,
            "egress": str(spec.get("egress") or ""),
            "error": error,
            "error_code": error_code,
            "since": float(spec.get("started") or 0) if running else 0.0,
            "pid": pid,
            # главный узел не слушает - трафик ПК ждёт (killswitch); UI показывает это как проблему
            "socks_alive": _socks_alive(port) if (running and probe) else False,
            "conflict_tuns": conflicts,
            "conflict_warning": format_conflict_warning(conflicts),
        }

    # ── запуск ──
    def _fail(self, text: str, *, code: str = "") -> bool:
        self.error = text
        self.error_code = str(code or "")
        self._error_at = time.time()
        self._starting_since = 0.0
        log.warning("системный TUN: %s", text)
        return False

    def start(self, spec: SystemTunSpec) -> bool:
        """Поднять TUN (один запрос UAC). Уже работает - перезапуск. False - не запущен, причина в status()["error"].
        True - помощник запущен; дождаться адаптера - wait_started()."""
        if sys.platform != "win32":
            return self._fail("системный TUN сделан только для Windows")
        from .amneziawg import AmneziaWGError, allow_tethering_enabled, ensure_mihomo, physical_interface
        try:
            exe = Path(self.exe) if self.exe else ensure_mihomo()
        except AmneziaWGError as exc:
            return self._fail(str(exc))
        egress = str(spec.egress or "").strip() or physical_interface(force=True)
        if not egress:
            # без физического выхода DIRECT ушёл бы в наш же TUN (петля) - не поднимаем; UAC не вызывался
            msg = NO_EGRESS_ERROR_PREFIX
            if not allow_tethering_enabled():
                msg += " (для USB-тетеринга / PdaNet включите опцию в ⚙ → Расширенные настройки)"
            return self._fail(msg, code=ERR_NO_EGRESS)
        if self.status(probe=False)["state"] in ("running", "starting"):
            self.stop(wait=8.0)
        spec = SystemTunSpec(socks_port=int(spec.socks_port), tun_name=spec.tun_name or TUN_NAME,
                             direct_programs=list(spec.direct_programs or []), egress=egress,
                             direct_domains=list(spec.direct_domains or []),
                             direct_hosts=dict(spec.direct_hosts or {}),
                             controller_port=spec.controller_port, controller_secret=spec.controller_secret,
                             app_rules=list(spec.app_rules or []),
                             fallback_ports=_fallback_ports(spec.fallback_ports, int(spec.socks_port)),
                             direct_server_ips=list(spec.direct_server_ips or []),
                             mtu=_effective_mtu(spec.mtu),
                             block_quic=bool(spec.block_quic))
        conflicts = detect_conflicting_tuns(own_names=(spec.tun_name, "v2s-apps"))
        if conflicts:
            log.warning("системный TUN: %s", format_conflict_warning(conflicts))
        if not _controller(spec)[0]:
            # контроллер для reload(): свободный локальный порт и случайный секрет (в журнал не пишется)
            try:
                spec.controller_port, spec.controller_secret = _free_port(), secrets.token_hex(16)
            except OSError as exc:
                spec.controller_port, spec.controller_secret = 0, ""
                log.warning("системный TUN: нет порта для контроллера mihomo (%s) - reload() работать не будет", exc)
        try:
            cfg = build_config(spec)
        except ValueError as exc:
            return self._fail(str(exc))
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            (self.dir / "config.yaml").write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
            helper = self.dir / "helper.ps1"
            # BOM: Windows PowerShell 5.1 без него читает скрипт в ANSI и портит кириллицу
            helper.write_text(HELPER_PS1, encoding="utf-8-sig")
            for name in ("stop", "status.json"):
                try:
                    (self.dir / name).unlink()
                except OSError:
                    pass
            (self.dir / "spec.json").write_text(json.dumps({
                "socks_port": spec.socks_port, "tun_name": spec.tun_name, "egress": egress, "started": time.time(),
                "controller_port": spec.controller_port, "controller_secret": spec.controller_secret,
                "mtu": _effective_mtu(spec.mtu),
            }, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            return self._fail(f"не удалось подготовить {self.dir}: {exc}")

        args = (f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{helper}" '
                f'-Exe "{exe}" -Dir "{self.dir}" -ParentPid {os.getpid()} -Egress "{egress}" -TunName {spec.tun_name}')
        log.info("системный TUN %s: весь IPv4 -> SOCKS5 127.0.0.1:%s; DIRECT через %s; прямые программы: %s",
                 spec.tun_name, spec.socks_port, egress, ", ".join(_program_paths(spec.direct_programs)) or "-")
        self.error = ""
        self.error_code = ""
        self._error_at = 0.0
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", args, str(self.dir), 0)
        if rc <= 32:
            if rc == 5:
                return self._fail("запрос прав администратора (UAC) отклонён — без них TUN не создать")
            return self._fail(f"не удалось запустить помощник TUN (код {rc})")
        self.error = ""
        self.error_code = ""
        self._error_at = 0.0
        self._starting_since = time.time()
        self._last_reload_at = -1e9
        self._reload_deferred = False
        return True

    def wait_started(self, timeout: float = START_WAIT) -> dict[str, Any]:
        """Дождаться, пока TUN заработает или помощник сообщит об ошибке."""
        deadline = time.time() + timeout
        st = self.status(probe=False)
        while time.time() < deadline and st["state"] == "starting":
            time.sleep(0.5)
            st = self.status(probe=False)
        return self.status()

    def stop(self, wait: float = 8.0) -> None:
        """Попросить помощника погасить TUN (он с правами администратора - сами процесс не убьём)."""
        self._starting_since = 0.0
        self._last_reload_at = -1e9
        self._reload_deferred = False
        if self.status(probe=False)["state"] not in ("running", "starting"):
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "stop").write_text("stop", encoding="utf-8")
        deadline = time.time() + wait
        while time.time() < deadline and self.status(probe=False)["state"] == "running":
            time.sleep(0.3)

    # ── новый конфиг без перезапуска ──
    def _reload_fail(self, text: str) -> bool:
        self.error = text
        log.warning("системный TUN: конфиг на лету не обновлён: %s", text)
        return False

    def reload(self, spec: SystemTunSpec) -> bool:
        """Отдать работающему TUN новый конфиг (direct_hosts / direct_domains / direct_programs) без перезапуска
        помощника, то есть без нового запроса UAC. socks_port / tun_name / egress / контроллер - из spec.json
        текущего запуска. True - mihomo принял конфиг (или конфиг не изменился - тогда запроса нет). False - TUN не
        работает / запущен без контроллера / mihomo отказал / сменились socks_port, tun_name, egress (нужен обычный
        перезапуск - решает вызывающий); причина - в self.error и в журнале. Исключений не бросает, дольше ~6 с
        не держит.

        mihomo 1.19 (hub/route/configs.go updateConfigs -> hub/executor ApplyConfig): конфиг уходит телом запроса
        ("payload") - проверка пути SAFE_PATHS к нему не применяется (config.yaml лежит вне рабочей папки -d).
        Адаптер и маршруты не трогаются: listener.ReCreateTun при том же разделе tun (Tun.Equal) только зовёт
        OnReload; hosts, DNS, правила и прокси заменяются в памяти, контроллер не перезапускается."""
        try:
            with self._reload_lock:
                return self._reload(spec)
        except Exception as exc:  # noqa: BLE001 - обещано не бросать
            return self._reload_fail(f"{type(exc).__name__}: {exc}")

    def _reload(self, spec: SystemTunSpec) -> bool:
        if self.status(probe=False)["state"] != "running":
            return self._reload_fail("TUN не работает")
        cur = self._read("spec.json")
        run = SystemTunSpec(socks_port=int(cur.get("socks_port") or 0),
                            tun_name=str(cur.get("tun_name") or TUN_NAME), egress=str(cur.get("egress") or ""),
                            controller_port=int(cur.get("controller_port") or 0),
                            controller_secret=str(cur.get("controller_secret") or ""))
        cport, secret = _controller(run)
        if not cport:
            return self._reload_fail("TUN запущен без контроллера mihomo (нужен перезапуск)")
        if int(spec.socks_port) != run.socks_port:
            return self._reload_fail(f"сменился порт главного узла ({run.socks_port} -> {spec.socks_port})")
        tun_name = str(spec.tun_name or TUN_NAME).strip() or TUN_NAME
        if tun_name != run.tun_name:
            return self._reload_fail(f"сменилось имя адаптера ({run.tun_name} -> {tun_name})")
        egress = str(spec.egress or "").strip()
        if egress and egress != run.egress:
            return self._reload_fail(f"сменился физический интерфейс ({run.egress} -> {egress})")
        run.direct_programs = list(spec.direct_programs or [])
        run.direct_domains = list(spec.direct_domains or [])
        run.direct_hosts = dict(spec.direct_hosts or {})
        run.app_rules = list(spec.app_rules or [])
        run.fallback_ports = _fallback_ports(spec.fallback_ports, run.socks_port)
        run.direct_server_ips = list(spec.direct_server_ips or [])
        run.block_quic = bool(spec.block_quic)
        # Сохраняем текущий MTU работающего адаптера, чтобы mihomo не пересоздавал Wintun на горячем reload
        run.mtu = int(cur.get("mtu") or 0)
        new_cfg = build_config(run)
        text = json.dumps(new_cfg, ensure_ascii=False, indent=1)
        path = self.dir / "config.yaml"
        old_text: Optional[str] = None
        try:
            # config.yaml = конфиг, принятый mihomo (пишется при запуске и после удачного PUT)
            old_text = path.read_text(encoding="utf-8")
            if old_text == text:
                self._reload_deferred = False
                return True
        except (OSError, ValueError):
            # файла нет или он не читается как UTF-8 (UnicodeDecodeError) - конфиг просто уходит заново
            old_text = None
        old_cfg: Any = None
        if old_text is not None:
            try:
                old_cfg = json.loads(old_text)
            except ValueError:
                old_cfg = None
        now = self._clock()
        if (
            RELOAD_HOSTS_COOLDOWN_S > 0
            and now - self._last_reload_at < RELOAD_HOSTS_COOLDOWN_S
            and _is_hosts_only_change(old_cfg, new_cfg)
        ):
            self._reload_deferred = True
            return True
        body = json.dumps({"payload": text}, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {secret}"}
        url = f"http://127.0.0.1:{cport}/configs?force=true"
        try:
            code, answer = self.http_put(url, body, headers, RELOAD_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - нет соединения, таймаут
            return self._reload_fail(f"контроллер mihomo 127.0.0.1:{cport} не отвечает: {exc}")
        if not 200 <= int(code) < 300:
            return self._reload_fail(f"mihomo отклонил конфиг (HTTP {code}): {str(answer or '').strip()[:300]}")
        self._last_reload_at = self._clock()
        self._reload_deferred = False
        try:
            _write_atomic(path, text)
        except OSError as exc:
            # mihomo уже работает с новым конфигом; файл - только образец и сравнение при следующем reload
            log.warning("системный TUN: конфиг принят, но %s не записан: %s", path, exc)
        log.info("системный TUN: конфиг обновлён на лету (hosts: %s, прямых программ: %s, приложений: %s, резервов: %s)",
                 len(_hosts(run.direct_hosts)), len(_program_paths(run.direct_programs)),
                 len(run.app_rules), len(run.fallback_ports))
        return True

    def log_tail(self, n: int = 15) -> list[str]:
        try:
            lines = (self.dir / "mihomo.log").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        return lines[-n:]

    def traffic_report(self, port: int, last: int = 12, name: str = "") -> TrafficReport:
        """Что системный TUN отправил в прокси на `port` (или в группу `name`, "app-ktalk1"): строки лога mihomo."""
        try:
            with open(self.dir / "mihomo.log", "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 1_000_000))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            text = ""
        return parse_traffic(text, name or f"socks-{port}", last=last)


_manager: Optional[SystemTunManager] = None


def manager() -> SystemTunManager:
    """Общий на процесс менеджер."""
    global _manager
    if _manager is None:
        _manager = SystemTunManager()
    return _manager


def start(spec: SystemTunSpec) -> bool:
    return manager().start(spec)


def stop() -> None:
    manager().stop()


def status() -> dict[str, Any]:
    return manager().status()


def reload(spec: SystemTunSpec) -> bool:
    """Новый конфиг работающему TUN без перезапуска и UAC (SystemTunManager.reload); False - нужен перезапуск."""
    return manager().reload(spec)


def wait_started(timeout: float = START_WAIT) -> dict[str, Any]:
    return manager().wait_started(timeout)
