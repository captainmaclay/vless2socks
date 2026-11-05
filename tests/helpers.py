"""Вспомогательные заглушки для тестов: SOCKS5-клиент, HTTP- и UDP-эхо-серверы."""

from __future__ import annotations

import asyncio
import socket
import struct


async def socks5_connect(
    proxy_host: str,
    proxy_port: int,
    dst_host: str,
    dst_port: int,
    username: str = "",
    password: str = "",
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, int]:
    """Пройти рукопожатие SOCKS5 CONNECT. Возвращает (reader, writer, REP)."""
    reader, writer = await asyncio.open_connection(proxy_host, proxy_port)

    if username:
        writer.write(b"\x05\x01\x02")
    else:
        writer.write(b"\x05\x01\x00")
    await writer.drain()

    ver, method = await reader.readexactly(2)
    assert ver == 5, ver

    if method == 0x02:
        u = username.encode()
        p = password.encode()
        writer.write(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
        await writer.drain()
        _, status = await reader.readexactly(2)
        if status != 0:
            writer.close()
            raise PermissionError("SOCKS5: аутентификация отклонена")
    elif method == 0xFF:
        writer.close()
        raise PermissionError("SOCKS5: сервер не принял метод аутентификации")

    host = dst_host.encode()
    writer.write(
        b"\x05\x01\x00\x03" + bytes([len(host)]) + host + struct.pack("!H", dst_port)
    )
    await writer.drain()

    head = await reader.readexactly(4)
    rep, atyp = head[1], head[3]
    if atyp == 0x01:
        await reader.readexactly(4 + 2)
    elif atyp == 0x04:
        await reader.readexactly(16 + 2)
    elif atyp == 0x03:
        n = (await reader.readexactly(1))[0]
        await reader.readexactly(n + 2)
    return reader, writer, rep


async def socks5_udp_associate(
    proxy_host: str, proxy_port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, tuple[str, int]]:
    """Выполнить UDP ASSOCIATE. Возвращает (control reader/writer, relay addr)."""
    reader, writer = await asyncio.open_connection(proxy_host, proxy_port)
    writer.write(b"\x05\x01\x00")
    await writer.drain()
    await reader.readexactly(2)

    writer.write(b"\x05\x03\x00\x01" + socket.inet_aton("0.0.0.0") + b"\x00\x00")
    await writer.drain()

    head = await reader.readexactly(4)
    assert head[1] == 0x00, f"UDP ASSOCIATE отклонён, REP={head[1]}"
    atyp = head[3]
    if atyp == 0x01:
        body = await reader.readexactly(6)
        host = socket.inet_ntoa(body[:4])
    elif atyp == 0x04:
        body = await reader.readexactly(18)
        host = socket.inet_ntop(socket.AF_INET6, body[:16])
    else:
        n = (await reader.readexactly(1))[0]
        body = await reader.readexactly(n + 2)
        host = body[:n].decode()
    (port,) = struct.unpack("!H", body[-2:])
    return reader, writer, (host, port)


def pack_socks_udp(host: str, port: int, payload: bytes) -> bytes:
    raw = host.encode()
    return b"\x00\x00\x00\x03" + bytes([len(raw)]) + raw + struct.pack("!H", port) + payload


def unpack_socks_udp(packet: bytes) -> tuple[str, int, bytes]:
    atyp = packet[3]
    off = 4
    if atyp == 0x01:
        host = socket.inet_ntoa(packet[off : off + 4])
        off += 4
    elif atyp == 0x04:
        host = socket.inet_ntop(socket.AF_INET6, packet[off : off + 16])
        off += 16
    else:
        n = packet[off]
        off += 1
        host = packet[off : off + n].decode()
        off += n
    (port,) = struct.unpack("!H", packet[off : off + 2])
    return host, port, packet[off + 2 :]


class TinyHttpServer:
    """HTTP/1.1-сервер на пару строк: отвечает эхом на путь запроса."""

    def __init__(self, host: str = "127.0.0.1") -> None:
        self.host = host
        self._server: asyncio.AbstractServer | None = None
        self.hits: list[str] = []

    @property
    def port(self) -> int:
        assert self._server and self._server.sockets
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> "TinyHttpServer":
        self._server = await asyncio.start_server(self._handle, self.host, 0)
        return self

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=5)
            path = request_line.decode("latin-1").split(" ")[1] if request_line else "/"
            self.hits.append(path)
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5)
                if line in (b"\r\n", b"\n", b""):
                    break
            body = f"echo:{path}".encode()
            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/plain\r\n"
                + f"Content-Length: {len(body)}\r\n".encode()
                + b"Connection: close\r\n\r\n"
                + body
            )
            await writer.drain()
        except (asyncio.TimeoutError, ConnectionError, IndexError, OSError):
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass


class UdpEchoServer(asyncio.DatagramProtocol):
    """UDP-эхо: возвращает b'echo:' + payload."""

    def __init__(self) -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self.received: list[bytes] = []

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        self.received.append(data)
        if self.transport:
            self.transport.sendto(b"echo:" + data, addr)

    @property
    def port(self) -> int:
        assert self.transport
        return self.transport.get_extra_info("sockname")[1]


async def start_udp_echo(host: str = "127.0.0.1") -> tuple[UdpEchoServer, asyncio.DatagramTransport]:
    loop = asyncio.get_running_loop()
    proto = UdpEchoServer()
    transport, _ = await loop.create_datagram_endpoint(lambda: proto, local_addr=(host, 0))
    return proto, transport


# ── mods (MODS_CONTRACT.md Stage 4): what mod "profiles" would push to the host, put straight into its stores ──
MOD_ID = "profiles"


def card_key(pid, mod_id: str = MOD_ID) -> tuple:
    """Host key of a mod's card."""
    return ("mod", mod_id, str(pid))


def tag_node(app, port: int, protected: str = "…", keep_fresh: bool = True, mod_id: str = MOD_ID, **entry) -> None:
    """Tag node ``port`` as mod ``mod_id`` would (a complete set: earlier tag_node calls on this app stay in it).
    entry: other tag fields (label, label_color, badges, links, menu); protected="" = not protected."""
    import json
    import mod_nodes
    tagged = app.__dict__.setdefault("_test_tagged", {}).setdefault(mod_id, {})
    tag = dict(entry)
    if protected:
        tag["protected"] = protected
    if keep_fresh:
        tag["keep_fresh"] = True
    tagged[str(int(port))] = tag
    raw = json.dumps({"api": 2, "mod": mod_id, "rev": len(tagged), "complete": True, "nodes": tagged},
                     ensure_ascii=False)
    app._node_tags_store().put(mod_id, mod_nodes.parse(raw, mod_id))


def push_tags(app, data: dict, lang: str = None) -> None:
    """The node tags mod "profiles" builds from its store data (mods/profiles/node_tags.py)."""
    import json
    import i18n
    import mod_nodes
    import node_tags
    built = node_tags.build_tags({"profiles": data["profiles"]}, lang or i18n.get_current_language(), 1)
    app._node_tags_store().put(MOD_ID, mod_nodes.parse(json.dumps(built, ensure_ascii=False), MOD_ID))


def push_cards(app, data: dict, lang: str = None, sort_default=None, installed=None, error: str = "") -> None:
    """The cards mod "profiles" builds from its store data (mods/profiles/cards.py), live in the host's store."""
    import json
    import cards
    import i18n
    import mod_cards
    kwargs = {"installed": installed} if installed else {}
    built = cards.build_cards({"profiles": data["profiles"], "error": error}, lang or i18n.get_current_language(), 1,
                              sort_default=sort_default, **kwargs)
    app._mod_cards_store().put(MOD_ID, mod_cards.parse(json.dumps(built, ensure_ascii=False), MOD_ID))


def console_patches(pc) -> list:
    """Patches (not started) for a ProfilesConsole built in a test: no control server, tray, pushers or workers -
    nothing reaches the real ports 10198 / 10199 - and no icon (an update before the window is withdrawn)."""
    from unittest import mock
    return [mock.patch.object(pc.ProfilesConsole, "_start_server"),
            mock.patch.object(pc.ProfilesConsole, "_start_tray"),
            mock.patch.object(pc.ProfilesConsole, "_start_workers"),
            mock.patch.object(pc.ProfilesConsole, "refresh"),
            mock.patch.object(pc.CardsPusher, "start"),
            mock.patch.object(pc, "icon_path", return_value=None),
            mock.patch.object(pc, "_set_app_id")]
