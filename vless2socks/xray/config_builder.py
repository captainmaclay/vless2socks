"""Сборка конфигурации xray-core из разобранной ``vless://`` ссылки.

Структура конфига описана в документации Xray:
inbounds[socks] -> outbounds[vless] + streamSettings.
Всё, что здесь генерируется, проверяется тестами побайтово — исправить
опечатку в имени поля иначе можно только по невнятной ошибке от xray.
"""

from __future__ import annotations

import copy
from typing import Any

from ..config import AppConfig
from ..url import (
    AmneziaWGServer,
    OpenVPNServer,
    SocksServer,
    VlessServer,
    WireGuardServer,
    is_xray_wg_compatible,
)

__all__ = ["build_xray_config", "describe_config", "redact_config", "apply_system_tun", "system_tun_mode"]

#: Имя поля streamSettings для каждого транспорта.
_TRANSPORT_SETTINGS_KEY = {
    "tcp": "tcpSettings",
    "ws": "wsSettings",
    "websocket": "wsSettings",
    "grpc": "grpcSettings",
    "http": "httpSettings",
    "h2": "httpSettings",
    "httpupgrade": "httpupgradeSettings",
    "splithttp": "splithttpSettings",
    "xhttp": "xhttpSettings",
    "quic": "quicSettings",
    "kcp": "kcpSettings",
    "mkcp": "kcpSettings",
}

#: xray ожидает "ws", а не "websocket"; "h2" он называет "http".
_NETWORK_ALIASES = {"websocket": "ws", "h2": "http", "mkcp": "kcp"}

# The node's OWN xray log (not the python logger: "info" there stays "info", its "готов:" is what gui.py waits for).
# "info" -> xray "warning" + no access log (CPU 19.11.2026): at info xray writes a line per connection (+ the access
# log to stdout by default), main.py pumps each into log.info -> stderr -> gui.py _reader -> _log, ~108 nodes at
# once - xray, the node python and the GUI all burnt CPU on traffic noise nobody parses. Only "debug" keeps xray's
# info/debug lines and the access log (an explicit troubleshooting choice).
_LOG_LEVELS = {
    "debug": "debug",
    "info": "warning",
    "warning": "warning",
    "warn": "warning",
    "error": "error",
    "none": "none",
}


def get_physical_gateway_ip() -> str | None:
    """Определить локальный IP физического шлюза в Windows, минуя виртуальные адаптеры (TUN)."""
    import sys
    from ..winroute import route_print_default
    if sys.platform == "win32":
        try:
            # Not simply the first 0.0.0.0/0 line: Happ adds its own full default route
            # (10.6.7.2 -> 10.6.7.1) next to the Wi-Fi one, and the order is not guaranteed.
            # Tunnel adapters (split /1 routes, on-link, 172.19.x) are skipped (bridge.py).
            from ..bridge import physical_interface
            return physical_interface(route_print_default())
        except Exception:
            pass
    return None


#: System TUN (build/system_tun_brief.md, 16.11.2026): the modes of a node's outbound binding
SYSTEM_TUN_OFF = "off"            # the option is off: as before (auto = the physical IP)
SYSTEM_TUN_DIRECT = "direct"      # a hop of the main node: the physical IP (auto) - never through its own TUN
SYSTEM_TUN_TUNNEL = "tunnel"      # any other node: no binding - its traffic goes into the system TUN
SYSTEM_TUN_EXPLICIT = "explicit"  # the node has its own sendThrough: never touched


def explicit_send_through(cfg: dict[str, Any]) -> str:
    """The sendThrough the user set for the node ("" / "auto" - none)."""
    val = str(cfg.get("sendThrough") or cfg.get("send_through") or "").strip()
    return "" if val.lower() == "auto" else val


def system_tun_mode(cfg: dict[str, Any], *, enabled: bool, direct: bool) -> str:
    """The binding mode of a node while the System TUN is `enabled`: `direct` - the node is a hop of the main node
    or of a chain "Напрямую, мимо TUN" (chains_model.tun_direct_plan); the node's own flag cfg "tun_bypass" counts
    as well (it wins over a chain without the flag)."""
    if explicit_send_through(cfg):
        return SYSTEM_TUN_EXPLICIT
    if not enabled:
        return SYSTEM_TUN_OFF
    return SYSTEM_TUN_DIRECT if direct or cfg.get("tun_bypass") is True else SYSTEM_TUN_TUNNEL


def apply_system_tun(cfg: dict[str, Any], *, enabled: bool, direct: bool, direct_xray: str = "") -> str:
    """The runtime cfg of a node (instances/.instance_<id>.json, never instances.json): while the System TUN is on,
    auto sendThrough is off for every node except the direct ones (system_tun_mode) - they keep auto = the physical
    IP and run `direct_xray` (bin/xray-direct.exe, ensure_direct_xray; a node with its own xrayPath keeps it) - and
    the nodes with an explicit sendThrough. Off - nothing changes. Returns the mode."""
    mode = system_tun_mode(cfg, enabled=enabled, direct=direct)
    if mode == SYSTEM_TUN_TUNNEL:
        cfg["sendThrough"] = "none"
    elif mode == SYSTEM_TUN_DIRECT:
        cfg["sendThrough"] = "auto"
        if direct_xray and not str(cfg.get("xrayPath") or "").strip():
            cfg["xrayPath"] = str(direct_xray)
    return mode


def effective_send_through(mode: str | None) -> str:
    """What a mode puts into the node's process: "none" (bin/xray.exe, no binding), "direct" (bin/xray-direct.exe +
    the physical IP), "auto" (bin/xray.exe + the physical IP, the option off); an explicit value is the node's own.
    A node started before the option (mode None) counts as "auto". Two modes with different values - restart."""
    return {SYSTEM_TUN_TUNNEL: "none", SYSTEM_TUN_EXPLICIT: "explicit",
            SYSTEM_TUN_DIRECT: "direct"}.get(mode or "", "auto")


#: the copy of xray the direct nodes run (a program LeakGuard can tell from bin/xray.exe, addendum 16.11.2026)
DIRECT_XRAY_EXE = "xray-direct.exe" if __import__("sys").platform == "win32" else "xray-direct"
_direct_checked: dict[str, tuple] = {}


def _sha256(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def ensure_direct_xray(src=None):
    """bin/xray-direct.exe = a byte copy of the xray found (bin/xray.exe): checked by size + SHA256 (again whenever
    either file changed - e.g. after tools/get_xray / the updater replaced xray), copied atomically when it differs.
    Returns its Path; the old copy when it cannot be replaced now (it runs); None - no xray / no copy."""
    import os
    import shutil
    from pathlib import Path
    try:
        if src is None:
            from .binary import find_xray
            src = find_xray()
        src = Path(src)
        dst = src.with_name(DIRECT_XRAY_EXE)
        st = src.stat()
        try:
            dt = dst.stat()
            dkey = (dt.st_mtime_ns, dt.st_size)
        except OSError:
            dkey = None
        key = (st.st_mtime_ns, st.st_size, dkey)
        if _direct_checked.get(str(dst)) == key:
            return dst
        if dkey is not None and dkey[1] == st.st_size and _sha256(dst) == _sha256(src):
            _direct_checked[str(dst)] = key
            return dst
        tmp = dst.with_name(f"{dst.name}.{os.getpid()}.tmp")
        shutil.copy2(src, tmp)
        try:
            os.replace(tmp, dst)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
            return dst if dkey is not None else None
        dt = dst.stat()
        _direct_checked[str(dst)] = (st.st_mtime_ns, st.st_size, (dt.st_mtime_ns, dt.st_size))
        return dst
    except Exception:
        return None


def build_xray_config(
    config: AppConfig,
    *,
    legacy_vnext: bool = False,
    awg_engine: str = "",
) -> dict[str, Any]:
    """Собрать полный конфиг xray для текущих настроек.

    :param legacy_vnext: старая форма outbound с вложенностью ``vnext``/``users``.
        Xray убрал её в PR #5101 (ветка 26.x), но она нужна тем, у кого уже
        лежит бинарник постарше. Ошибиться форматом нельзя — xray просто
        откажется читать конфиг, поэтому :class:`XrayProcess` при отказе
        пробует вторую форму автоматически.
    :param awg_engine: движок AmneziaWG (``"xray-native"`` строит нативный
        ``wireguard`` outbound прямо в xray; остальные ходят в локальный SOCKS5
        внешнего движка ``mihomo`` / ``awg-wireproxy``). Если не задан, берётся
        из ``config.extra["awg_engine"]``.
    """
    eff_awg_engine = str(
        awg_engine
        or getattr(config, "awg_engine", "")
        or (getattr(config, "extra", None) or {}).get("awg_engine", "")
        or ""
    ).strip().lower()
    use_awg_native = isinstance(config.server, AmneziaWGServer) and eff_awg_engine == "xray-native"

    if isinstance(config.server, SocksServer):
        primary_outbound = _socks_outbound(config.server)
    elif use_awg_native:
        primary_outbound = _amneziawg_native_outbound(config.server)
    elif isinstance(config.server, AmneziaWGServer):
        # До WireGuardServer: это его наследник, внешний движок (mihomo / awg-wireproxy)
        primary_outbound = _amneziawg_outbound(config.server)
    elif isinstance(config.server, WireGuardServer):
        primary_outbound = _wireguard_outbound(config.server)
    elif isinstance(config.server, OpenVPNServer):
        primary_outbound = _openvpn_outbound(config.server)
    else:
        primary_outbound = _vless_outbound(config.server, legacy_vnext=legacy_vnext)

    send_through = getattr(config, "send_through", "")
    # WireGuard и xray-native AmneziaWG используют мост через dialerProxy в самом xray;
    # внешний AWG (mihomo / awg-wireproxy) подключается к мосту сам.
    bridge_via = (getattr(config, "bridge_via", "")
                  if isinstance(config.server, (VlessServer, SocksServer, WireGuardServer))
                  and (not isinstance(config.server, AmneziaWGServer) or use_awg_native) else "")
    if isinstance(config.server, OpenVPNServer):
        pass  # выход задаёт привязка к адаптеру туннеля, физический IP её бы сломал
    elif isinstance(config.server, AmneziaWGServer) and not use_awg_native:
        pass  # outbound идёт в 127.0.0.1 (mihomo/wireproxy): с физического IP туда не подключиться
    elif bridge_via:
        # Bridge: к серверу узла идём через локальный SOCKS5 узла-моста (bridge.py); свой сокет
        # outbound не открывает, привязка к адаптеру не нужна - её делает сам мост
        from ..bridge import OUTBOUND_TAG
        stream = primary_outbound.setdefault("streamSettings", {})
        stream.setdefault("sockopt", {})["dialerProxy"] = OUTBOUND_TAG
        if primary_outbound.get("protocol") == "wireguard":
            # WG поверх UDP-over-SOCKS внутри VLESS/цепочки: MTU 1420 даёт PMTUD blackhole
            # на TLS handshake и крупных пакетах; ограничиваем до 1280 (как dup_vps_model.DEFAULT_MTU).
            wg_s = primary_outbound.setdefault("settings", {})
            cur_mtu = int(wg_s.get("mtu") or 0)
            if cur_mtu == 0 or cur_mtu > 1280:
                wg_s["mtu"] = 1280
    elif send_through == "none":
        pass
    elif send_through and send_through != "auto":
        primary_outbound["sendThrough"] = send_through
    else:
        # Автоматически на Windows: направлять исходящий сокет Xray через реальный
        # физический адаптер, чтобы туннель не перехватывался локальными TUN (Throne, Sing-box).
        phys_ip = get_physical_gateway_ip()
        if phys_ip:
            primary_outbound["sendThrough"] = phys_ip

    outbounds = [primary_outbound]
    if bridge_via:
        from ..bridge import outbound as bridge_outbound
        outbounds.append(bridge_outbound(bridge_via))
    routing = None
    dns = None

    fallback = _split_tunnel_fallback(config)
    if fallback:
        # WireGuard со split tunnel: в туннель уходит только то, что сервер согласен принять
        # (AllowedIPs), всё остальное — через локальный SOCKS5 (обычно System Proxy), а не в никуда.
        fb_host, fb_port = fallback
        inbound_tags = ["socks-in", "http-in", _DNS_TAG]
        # Домен в WireGuard-outbound резолвится его собственным стеком внутри туннеля (публичный DNS),
        # а split tunnel туда не пускает — соединение висит. Отдаём в туннель уже готовый IP.
        primary_outbound["targetStrategy"] = "ForceIPv4"
        outbounds.append({
            "tag": "fallback",
            "protocol": "socks",
            "settings": {"servers": [{"address": fb_host, "port": fb_port}]},
        })
        if getattr(config, "killswitch", False):
            outbounds.append({
                "tag": "block",
                "protocol": "blackhole",
                "settings": {"response": {"type": "none"}},
            })
        outbounds.append(_direct_outbound())
        # Имена разрешает сам xray (иначе рабочий домен не сопоставить с AllowedIPs), причём запросы
        # идут по тем же правилам: к внутреннему DNS — в туннель, к публичному — через fallback,
        # то есть мимо DNS провайдера.
        servers: list[Any] = [f"tcp://{ip}" for ip in (getattr(config.server, "dns", None) or _DEFAULT_SPLIT_DNS)]
        endpoint_host = _endpoint_domain(config.server)
        if endpoint_host:
            # Домен сервера WireGuard xray тоже разрешает этим DNS. Его запросы идут через fallback, и
            # если fallback лежит, туннель не поднимается вовсе: рукопожатие даже не отправляется
            # ("failed to set endpoint ... record not found", 17.11.2026). Адрес самого сервера берём у
            # системного резолвера ("localhost" - мимо маршрутизации), туннель от fallback не зависит.
            servers.insert(0, {"address": "localhost", "domains": [f"full:{endpoint_host}"]})
        dns = {
            "tag": _DNS_TAG,
            "servers": servers,
            "queryStrategy": "UseIPv4",
        }
        routing = {
            # IPOnDemand, а не IPIfNonMatch: второе правило ловит всё подряд, поэтому имя нужно
            # разрешить уже на первом (IP-) правиле, иначе рабочие домены уйдут в fallback.
            "domainStrategy": "IPOnDemand",
            "rules": [
                {
                    "type": "field",
                    "ip": list(config.server.allowed_ips),
                    "outboundTag": "proxy",
                },
                {
                    "type": "field",
                    "inboundTag": inbound_tags,
                    "outboundTag": "fallback",
                },
            ],
        }
    elif getattr(config, "killswitch", False):
        outbounds.append({
            "tag": "block",
            "protocol": "blackhole",
            "settings": {"response": {"type": "none"}},
        })
        outbounds.append(_direct_outbound())
        routing = {
            "domainStrategy": "AsIs",
            "rules": [
                {
                    "type": "field",
                    "inboundTag": ["socks-in", "http-in"],
                    "outboundTag": "proxy",
                },
                {
                    "type": "field",
                    "inboundTag": ["socks-in", "http-in"],
                    "outboundTag": "block",
                },
            ],
        }
    else:
        outbounds.append(_direct_outbound())

    if isinstance(config.server, OpenVPNServer):
        # Имена разрешает xray через DNS, полученный от сервера, и тоже через туннель:
        # системный резолвер ответил бы мимо VPN (утечка и чужая геолокация).
        dns = {
            "servers": list(config.server.dns or _DEFAULT_SPLIT_DNS),
            "queryStrategy": "UseIPv4",
        }
    elif use_awg_native and dns is None:
        has_ipv6 = _local_addresses_have_ipv6(config.server)
        dns_servers: list[Any] = list(_filter_awg_dns(getattr(config.server, "dns", None), has_ipv6=has_ipv6))
        endpoint_host = _endpoint_domain(config.server)
        if endpoint_host:
            dns_servers.insert(0, {"address": "localhost", "domains": [f"full:{endpoint_host}"]})
        dns = {
            "servers": dns_servers,
            "queryStrategy": "UseIP" if has_ipv6 else "UseIPv4",
        }

    res = {
        "log": _log_section(config.log_level),
        "inbounds": [_socks_inbound(config), _http_inbound(config)],
        "outbounds": outbounds,
    }
    if routing:
        res["routing"] = routing
    if dns:
        res["dns"] = dns
    return res


def _log_section(level: str) -> dict[str, Any]:
    """xray "log": the level by _LOG_LEVELS; the access log and the DNS log only at "debug" ("access": "none" - an
    omitted "access" means stdout, a line per connection)."""
    lvl = _LOG_LEVELS.get(str(level or "").lower(), "warning")
    if lvl == "debug":
        return {"loglevel": "debug"}
    return {"loglevel": lvl, "access": "none", "dnsLog": False}


_DNS_TAG = "dns-out"
_DEFAULT_SPLIT_DNS = ("8.8.8.8", "1.1.1.1")
_DEFAULT_ROUTES = {"0.0.0.0/0", "::/0"}


def _endpoint_domain(server: Any) -> str:
    """The WireGuard server address when it is a domain name ("" - an IP address / none)."""
    import ipaddress

    host = str(getattr(server, "address", "") or "").strip().strip("[]")
    if not host:
        return ""
    try:
        ipaddress.ip_address(host)
        return ""
    except ValueError:
        return host


def _split_tunnel_fallback(config: AppConfig) -> tuple[str, int] | None:
    """Адрес fallback-прокси, если профиль — WireGuard с неполным AllowedIPs и fallback задан."""
    server = config.server
    if not isinstance(server, WireGuardServer):
        return None
    allowed = [str(a).strip() for a in (getattr(server, "allowed_ips", None) or [])]
    if not allowed or _DEFAULT_ROUTES & set(allowed):
        return None

    raw = str(getattr(config, "fallback_proxy", "") or "").strip()
    bridge_via = str(getattr(config, "bridge_via", "") or "").strip()
    if bridge_via and not isinstance(server, AmneziaWGServer):
        # Узел с On-Bridge (решение пользователя 17.11.2026): всё вне AllowedIPs выходит через тот же мост, что
        # несёт туннель, - с IP моста, а не через System Proxy. Порт моста служебной цепочки пропускает это
        # только для WireGuard со split tunnel (chain_runtime.split_tunnel_url, SYSTEM_PROFILE_SPEC.md 15.7).
        raw = bridge_via
    host, _, port_str = raw.rpartition(":")
    if not host or not port_str.isdigit():
        return None
    port = int(port_str)
    if port == config.listen_port and host == config.listen_host:
        # Сам на себя: получилась бы петля.
        return None
    return host, port


# ------------------------------------------------------------------- inbound


def _http_inbound(config: AppConfig) -> dict[str, Any]:
    return {
        "tag": "http-in",
        "listen": config.listen_host,
        "port": config.listen_port + 10000,
        "protocol": "http",
        "settings": {},
        "sniffing": {
            "enabled": True,
            "destOverride": ["http", "tls"],
            "routeOnly": False,
        },
    }


def _socks_inbound(config: AppConfig) -> dict[str, Any]:
    settings: dict[str, Any] = {"udp": bool(config.udp_enabled)}
    if config.auth_required:
        settings["auth"] = "password"
        settings["accounts"] = [
            {"user": config.username, "pass": config.password}
        ]
    else:
        settings["auth"] = "noauth"

    return {
        "tag": "socks-in",
        "listen": config.listen_host,
        "port": config.listen_port,
        "protocol": "socks",
        "settings": settings,
        # Без sniffing xray отправит на сервер IP, уже разрешённый локально,
        # и удалённый DNS (socks5h) потеряет смысл.
        "sniffing": {
            "enabled": True,
            "destOverride": ["http", "tls", "quic"],
            "routeOnly": False,
        },
    }


# ------------------------------------------------------------------ outbound


def _vless_outbound(server: VlessServer, *, legacy_vnext: bool = False) -> dict[str, Any]:
    if legacy_vnext:
        user: dict[str, Any] = {
            "id": server.user_id,
            "encryption": server.encryption or "none",
            "level": 0,
        }
        if server.flow:
            user["flow"] = server.flow
        settings: dict[str, Any] = {
            "vnext": [
                {"address": server.address, "port": server.port, "users": [user]}
            ]
        }
    else:
        # Современная форма: адрес и пользователь лежат прямо в settings.
        # Ровно так выглядит официальный пример XTLS для VLESS+Vision+REALITY.
        settings = {
            "address": server.address,
            "port": server.port,
            "id": server.user_id,
            "encryption": server.encryption or "none",
        }
        if server.flow:
            settings["flow"] = server.flow

    return {
        "tag": "proxy",
        "protocol": "vless",
        "settings": settings,
        "streamSettings": _stream_settings(server),
    }


def _socks_outbound(server: SocksServer) -> dict[str, Any]:
    srv: dict[str, Any] = {
        "address": server.address,
        "port": int(server.port),
    }
    if server.username:
        srv["users"] = [
            {
                "user": server.username,
                "pass": server.password or "",
                "level": 0,
            }
        ]
    return {
        "tag": "proxy",
        "protocol": "socks",
        "settings": {
            "servers": [srv]
        },
    }


def _wireguard_outbound(server: WireGuardServer) -> dict[str, Any]:
    peer: dict[str, Any] = {
        "publicKey": server.peer_public_key,
        "endpoint": f"{server.address}:{int(server.port)}",
    }
    if server.preshared_key:
        peer["preSharedKey"] = server.preshared_key
    if getattr(server, "allowed_ips", None):
        peer["allowedIPs"] = list(server.allowed_ips)
    keepalive = int(getattr(server, "keep_alive", 0) or 0)
    if keepalive > 0:
        peer["keepAlive"] = keepalive

    wg_settings: dict[str, Any] = {
        "secretKey": server.secret_key,
        "address": list(server.local_address),
        "peers": [peer],
        "noKernelTun": True,
    }
    if server.mtu:
        wg_settings["mtu"] = int(server.mtu)
    if server.reserved:
        wg_settings["reserved"] = list(server.reserved)

    return {
        "tag": "proxy",
        "protocol": "wireguard",
        "settings": wg_settings,
    }


def _local_addresses_have_ipv6(server: Any) -> bool:
    import ipaddress

    for addr in getattr(server, "local_address", None) or []:
        try:
            if ipaddress.ip_interface(str(addr).strip()).ip.version == 6:
                return True
        except ValueError:
            continue
    return False


def _filter_awg_dns(dns_list: Any, *, has_ipv6: bool) -> list[str]:
    out: list[str] = []
    for raw in dns_list or []:
        item = str(raw or "").strip()
        if not item:
            continue
        if not has_ipv6 and ":" in item:
            continue
        if item not in out:
            out.append(item)
    return out or ["1.1.1.1", "8.8.8.8"]


def _amneziawg_native_outbound(server: AmneziaWGServer) -> dict[str, Any]:
    """Нативный Xray ``wireguard`` outbound для совместимого профиля AmneziaWG (без mihomo)."""
    if not is_xray_wg_compatible(server):
        raise ValueError(
            "AmneziaWG: профиль несовместим с xray-native "
            "(используются ненулевые S1..S4, нестандартные H1..H4, I1..I5 или AWG 3.x)"
        )
    keepalive = int(server.keep_alive) if getattr(server, "keep_alive", 0) else 25
    raw_mtu = int(getattr(server, "mtu", 0) or 0)
    mtu = min(raw_mtu, 1420) if raw_mtu > 0 else 1280
    has_ipv6 = _local_addresses_have_ipv6(server)
    host = str(server.address).strip().strip("[]")
    ep_host = f"[{host}]" if ":" in host else host

    peer: dict[str, Any] = {
        "publicKey": server.peer_public_key,
        "endpoint": f"{ep_host}:{int(server.port)}",
        "keepAlive": keepalive,
    }
    if server.preshared_key:
        peer["preSharedKey"] = server.preshared_key
    if getattr(server, "allowed_ips", None):
        peer["allowedIPs"] = list(server.allowed_ips)

    wg_settings: dict[str, Any] = {
        "secretKey": server.secret_key,
        "address": list(server.local_address),
        "peers": [peer],
        "mtu": mtu,
        "noKernelTun": True,
        "domainStrategy": "ForceIP" if has_ipv6 else "ForceIPv4",
    }
    if server.reserved:
        wg_settings["reserved"] = list(server.reserved)

    outbound: dict[str, Any] = {
        "tag": "proxy",
        "protocol": "wireguard",
        "settings": wg_settings,
    }

    awg = getattr(server, "awg", None) or {}
    try:
        jc = int(str(awg.get("Jc", "0")).strip() or "0")
    except ValueError:
        jc = 0
    if jc > 0:
        try:
            jmin = max(1, int(str(awg.get("Jmin", "1")).strip() or "1"))
        except ValueError:
            jmin = 1
        try:
            jmax = max(jmin, int(str(awg.get("Jmax", str(max(jmin, 3)))).strip() or str(max(jmin, 3))))
        except ValueError:
            jmax = max(jmin, 3)
        count = min(jc, 10)
        outbound["streamSettings"] = {
            "finalmask": {
                "udp": [
                    {
                        "type": "noise",
                        "settings": {
                            "reset": 0,
                            "noise": [{"rand": f"{jmin}-{jmax}", "delay": "0"} for _ in range(count)],
                        },
                    }
                ]
            }
        }
    return outbound


def _amneziawg_outbound(server: AmneziaWGServer) -> dict[str, Any]:
    if not server.local_socks_port:
        raise ValueError("AmneziaWG: туннель ещё не поднят (нет порта mihomo)")
    return {
        "tag": "proxy",
        "protocol": "socks",
        "settings": {"servers": [{"address": "127.0.0.1", "port": int(server.local_socks_port)}]},
    }


def _openvpn_outbound(server: OpenVPNServer) -> dict[str, Any]:
    if not server.interface:
        raise ValueError("OpenVPN: адаптер туннеля ещё не известен (туннель не поднят)")
    return {
        "tag": "proxy",
        "protocol": "freedom",
        "settings": {"domainStrategy": "UseIPv4"},
        "streamSettings": {"sockopt": {"interface": server.interface}},
    }


def _direct_outbound() -> dict[str, Any]:
    # Правил маршрутизации нет, поэтому весь трафик уходит в первый outbound.
    # Этот нужен только чтобы xray было куда отправить служебные соединения.
    return {"tag": "direct", "protocol": "freedom", "settings": {}}


def _stream_settings(server: VlessServer) -> dict[str, Any]:
    network = _NETWORK_ALIASES.get(server.network, server.network)
    stream: dict[str, Any] = {"network": network}

    transport = _transport_settings(server, network)
    if transport:
        stream[_TRANSPORT_SETTINGS_KEY.get(network, f"{network}Settings")] = transport

    if server.security == "reality":
        stream["security"] = "reality"
        stream["realitySettings"] = _reality_settings(server)
    elif server.security == "tls":
        stream["security"] = "tls"
        stream["tlsSettings"] = _tls_settings(server)
    else:
        stream["security"] = "none"

    return stream


def _transport_settings(server: VlessServer, network: str) -> dict[str, Any]:
    if network == "ws":
        settings: dict[str, Any] = {"path": server.path or "/"}
        host = server.host_header or server.sni
        if host:
            settings["headers"] = {"Host": host}
        return settings

    if network == "httpupgrade":
        settings = {"path": server.path or "/"}
        if server.host_header or server.sni:
            settings["host"] = server.host_header or server.sni
        return settings

    if network == "grpc":
        settings = {"serviceName": server.service_name}
        if server.extra.get("mode") == "multi":
            settings["multiMode"] = True
        return settings

    if network == "http":
        settings = {"path": server.path or "/"}
        host = server.host_header or server.sni
        if host:
            settings["host"] = [h.strip() for h in host.split(",") if h.strip()]
        return settings

    if network == "tcp" and server.header_type == "http":
        host = server.host_header or server.sni
        return {
            "header": {
                "type": "http",
                "request": {
                    "path": [server.path or "/"],
                    "headers": {"Host": [h.strip() for h in host.split(",") if h.strip()]},
                },
            }
        }

    return {}


def _tls_settings(server: VlessServer) -> dict[str, Any]:
    settings: dict[str, Any] = {
        "serverName": server.sni or server.address,
        "allowInsecure": bool(server.allow_insecure),
    }
    if server.alpn:
        settings["alpn"] = list(server.alpn)
    if server.fingerprint:
        # Здесь fp работает по-настоящему: у xray есть uTLS.
        settings["fingerprint"] = server.fingerprint
    return settings


def _reality_settings(server: VlessServer) -> dict[str, Any]:
    settings: dict[str, Any] = {
        "serverName": server.sni or server.address,
        "publicKey": server.public_key,
        # REALITY требует отпечатка; chrome — то, что подставляют панели по умолчанию.
        "fingerprint": server.fingerprint or "chrome",
        "show": False,
    }
    if server.short_id:
        settings["shortId"] = server.short_id
    if server.spider_x:
        settings["spiderX"] = server.spider_x
    return settings


# --------------------------------------------------------------------- вывод


def redact_config(config: dict[str, Any]) -> dict[str, Any]:
    """Копия конфига без UUID и паролей — для показа в логах и в --doctor."""
    safe = copy.deepcopy(config)
    for outbound in safe.get("outbounds", []):
        settings = outbound.get("settings", {})
        if settings.get("id"):  # современная плоская форма
            settings["id"] = _mask(settings["id"])
        for vnext in settings.get("vnext", []):  # старая форма
            for user in vnext.get("users", []):
                if user.get("id"):
                    user["id"] = _mask(user["id"])
        for server in settings.get("servers", []):  # SOCKS outbound
            for user in server.get("users", []):
                if user.get("pass"):
                    user["pass"] = "***"
        if outbound.get("protocol") == "wireguard":
            if settings.get("secretKey"):
                settings["secretKey"] = _mask(settings["secretKey"])
            for peer in settings.get("peers", []):
                if peer.get("preSharedKey"):
                    peer["preSharedKey"] = "***"
    for inbound in safe.get("inbounds", []):
        for account in inbound.get("settings", {}).get("accounts", []):
            if account.get("pass"):
                account["pass"] = "***"
    for outbound in safe.get("outbounds", []):
        reality = outbound.get("streamSettings", {}).get("realitySettings")
        if reality and reality.get("publicKey"):
            reality["publicKey"] = _mask(reality["publicKey"])
    return safe


def _mask(value: str) -> str:
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-4:]}"


def describe_config(config: dict[str, Any]) -> str:
    """Короткая сводка конфига одной строкой на каждый значимый параметр."""
    inbound = config["inbounds"][0]
    outbound = config["outbounds"][0]
    proto = outbound.get("protocol", "vless")

    if proto == "freedom" and outbound.get("tag") == "proxy":
        iface = outbound.get("streamSettings", {}).get("sockopt", {}).get("interface", "?")
        return "\n".join([
            f"inbound:  socks {inbound['listen']}:{inbound['port']} "
            f"({inbound['settings']['auth']}, udp={inbound['settings']['udp']})",
            f"outbound: openvpn-туннель [адаптер {iface}]",
        ])

    if proto == "wireguard":
        settings = outbound.get("settings", {})
        peers = settings.get("peers", [{}])
        peer = peers[0] if peers else {}
        allowed_hint = f" [allowedIPs={len(peer['allowedIPs'])} subnets]" if peer.get("allowedIPs") else ""
        lines = [
            f"inbound:  socks {inbound['listen']}:{inbound['port']} "
            f"({inbound['settings']['auth']}, udp={inbound['settings']['udp']})",
            f"outbound: wireguard {peer.get('endpoint')} [address={','.join(settings.get('address', []))}]{allowed_hint}",
        ]
        if any(o.get("tag") == "block" and o.get("protocol") == "blackhole" for o in config.get("outbounds", [])):
            lines.append("killswitch: активен (blackhole при утечке)")
        return "\n".join(lines)

    if proto == "socks":
        servers = outbound.get("settings", {}).get("servers", [{}])
        srv = servers[0] if servers else {}
        auth = "user/pass" if srv.get("users") else "no-auth"
        lines = [
            f"inbound:  socks {inbound['listen']}:{inbound['port']} "
            f"({inbound['settings']['auth']}, udp={inbound['settings']['udp']})",
            f"outbound: socks5 {srv.get('address')}:{srv.get('port')} [{auth}]",
        ]
        if any(o.get("tag") == "block" and o.get("protocol") == "blackhole" for o in config.get("outbounds", [])):
            lines.append("killswitch: активен (blackhole при утечке)")
        return "\n".join(lines)

    stream = outbound.get("streamSettings", {})
    settings = outbound.get("settings", {})
    if "vnext" in settings:
        target = settings["vnext"][0]
        peer, flow = target, target["users"][0].get("flow")
        shape = "vnext (старая форма)"
    else:
        peer, flow = settings, settings.get("flow")
        shape = "плоская форма"

    lines = [
        f"inbound:  socks {inbound['listen']}:{inbound['port']} "
        f"({inbound['settings']['auth']}, udp={inbound['settings']['udp']})",
        f"outbound: vless {peer.get('address')}:{peer.get('port')}  [{shape}]",
        f"поток:    network={stream.get('network')}, security={stream.get('security')}",
    ]
    if flow:
        lines.append(f"flow:     {flow}")
    if "realitySettings" in stream:
        r = stream["realitySettings"]
        lines.append(
            f"reality:  serverName={r['serverName']}, fingerprint={r['fingerprint']}"
            + (f", shortId={r['shortId']}" if r.get("shortId") else "")
        )
    if "tlsSettings" in stream:
        t = stream["tlsSettings"]
        lines.append(
            f"tls:      serverName={t['serverName']}, "
            f"allowInsecure={t['allowInsecure']}"
            + (f", fingerprint={t['fingerprint']}" if t.get("fingerprint") else "")
        )
    if any(o.get("tag") == "block" and o.get("protocol") == "blackhole" for o in config.get("outbounds", [])):
        lines.append("killswitch: активен (blackhole при утечке)")
    return "\n".join(lines)
