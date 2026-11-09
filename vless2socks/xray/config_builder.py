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
from ..url import AmneziaWGServer, OpenVPNServer, SocksServer, VlessServer, WireGuardServer

__all__ = ["build_xray_config", "describe_config", "redact_config"]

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

_LOG_LEVELS = {
    "debug": "debug",
    "info": "info",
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


def build_xray_config(config: AppConfig, *, legacy_vnext: bool = False) -> dict[str, Any]:
    """Собрать полный конфиг xray для текущих настроек.

    :param legacy_vnext: старая форма outbound с вложенностью ``vnext``/``users``.
        Xray убрал её в PR #5101 (ветка 26.x), но она нужна тем, у кого уже
        лежит бинарник постарше. Ошибиться форматом нельзя — xray просто
        откажется читать конфиг, поэтому :class:`XrayProcess` при отказе
        пробует вторую форму автоматически.
    """
    if isinstance(config.server, SocksServer):
        primary_outbound = _socks_outbound(config.server)
    elif isinstance(config.server, AmneziaWGServer):
        # До WireGuardServer: это его наследник, но протокол xray не знает (amneziawg.py)
        primary_outbound = _amneziawg_outbound(config.server)
    elif isinstance(config.server, WireGuardServer):
        primary_outbound = _wireguard_outbound(config.server)
    elif isinstance(config.server, OpenVPNServer):
        primary_outbound = _openvpn_outbound(config.server)
    else:
        primary_outbound = _vless_outbound(config.server, legacy_vnext=legacy_vnext)

    send_through = getattr(config, "send_through", "")
    # WireGuard тоже (08.11.2026): без моста узел с On-Bridge шёл напрямую и не получал handshake там, где
    # провайдер блокирует WireGuard. AmneziaWG - нет: он подключается из своего mihomo, не из xray.
    bridge_via = (getattr(config, "bridge_via", "")
                  if isinstance(config.server, (VlessServer, SocksServer, WireGuardServer))
                  and not isinstance(config.server, AmneziaWGServer) else "")
    if isinstance(config.server, OpenVPNServer):
        pass  # выход задаёт привязка к адаптеру туннеля, физический IP её бы сломал
    elif isinstance(config.server, AmneziaWGServer):
        pass  # outbound идёт в 127.0.0.1 (mihomo): с физического IP туда не подключиться
    elif bridge_via:
        # Bridge: к серверу узла идём через локальный SOCKS5 узла-моста (bridge.py); свой сокет
        # outbound не открывает, привязка к адаптеру не нужна - её делает сам мост
        from ..bridge import OUTBOUND_TAG
        stream = primary_outbound.setdefault("streamSettings", {})
        stream.setdefault("sockopt", {})["dialerProxy"] = OUTBOUND_TAG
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
        dns = {
            "tag": _DNS_TAG,
            "servers": [f"tcp://{ip}" for ip in (getattr(config.server, "dns", None) or _DEFAULT_SPLIT_DNS)],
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

    res = {
        "log": {"loglevel": _LOG_LEVELS.get(config.log_level.lower(), "warning")},
        "inbounds": [_socks_inbound(config), _http_inbound(config)],
        "outbounds": outbounds,
    }
    if routing:
        res["routing"] = routing
    if dns:
        res["dns"] = dns
    return res


_DNS_TAG = "dns-out"
_DEFAULT_SPLIT_DNS = ("8.8.8.8", "1.1.1.1")
_DEFAULT_ROUTES = {"0.0.0.0/0", "::/0"}


def _split_tunnel_fallback(config: AppConfig) -> tuple[str, int] | None:
    """Адрес fallback-прокси, если профиль — WireGuard с неполным AllowedIPs и fallback задан."""
    server = config.server
    if not isinstance(server, WireGuardServer):
        return None
    allowed = [str(a).strip() for a in (getattr(server, "allowed_ips", None) or [])]
    if not allowed or _DEFAULT_ROUTES & set(allowed):
        return None

    raw = str(getattr(config, "fallback_proxy", "") or "").strip()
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
