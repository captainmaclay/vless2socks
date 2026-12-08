"""Минимальный клиент SOCKS5 — им пользуются самопроверка, проверка IP и пробы цепочек.

Ходить через собственный локальный порт важно принципиально: так проверка
идёт ровно тем же путём, что и браузер пользователя, а не в обход него.

19.11.2026: соединения проб закрываются сбросом, а не FIN (hard_close:
SO_LINGER {1, 0}, abort транспорта и закрытие самого сокета) — и после
ответа, и при отказе или отмене. Так наш конец не остаётся в TIME_WAIT
(py-spy: мод цепочек тратил 63% CPU в ядре ОС, эфемерные порты были почти
исчерпаны). Пробы цепочек (chain_runtime.probe) спрашивают цели не разом, а
ступенькой; TLS-рукопожатие идёт в asyncio поверх open_via_socks5, и
отменённое сбрасывает свой сокет сразу.

19.11.2026: hard_close закрывает сам сокет не на потоке цикла: на машине, где
заняты почти все 16k эфемерных портов, closesocket блокируется на 1-12 с, и
закрытие на общем цикле проб (chain_runtime) замораживало все пробы — живые
цепочки получали ложные отказы. Теперь хэндл отвязывается от объекта сокета
(socket.detach) и закрывается в малом пуле daemon-потоков (_Closer); сброс
(SO_LINGER {1, 0}) и отсутствие TIME_WAIT те же, при невозможности передачи —
закрытие на месте, как раньше.
"""

from __future__ import annotations

import asyncio
import queue
import socket as _socket_mod
import struct
import threading

__all__ = ["Socks5ClientError", "open_via_socks5", "http_get_via_socks5", "hard_close"]


class Socks5ClientError(Exception):
    """Не удалось пройти через локальный SOCKS5."""


REPLY_MESSAGES = {
    0x01: "общая ошибка SOCKS-сервера",
    0x02: "соединение запрещено правилами",
    0x03: "сеть недоступна",
    0x04: "узел недоступен",
    0x05: "соединение отвергнуто",
    0x06: "истёк TTL",
    0x07: "команда не поддерживается",
    0x08: "тип адреса не поддерживается",
}


async def open_via_socks5(
    socks_host: str,
    socks_port: int,
    target_host: str,
    target_port: int,
    *,
    username: str = "",
    password: str = "",
    timeout: float = 20.0,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Открыть TCP-соединение до цели через локальный SOCKS5."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(socks_host, socks_port), timeout=timeout
        )
    except asyncio.TimeoutError:
        raise Socks5ClientError(
            f"таймаут подключения к {socks_host}:{socks_port}"
        ) from None
    except OSError as exc:
        raise Socks5ClientError(
            f"локальный SOCKS5 {socks_host}:{socks_port} недоступен: {exc}"
        ) from None

    try:
        await _negotiate(reader, writer, username, password, timeout)
        await _connect(reader, writer, target_host, target_port, timeout)
    except BaseException:
        hard_close(writer.transport)   # 19.11.2026: given up (a refusal / a cancelled probe) - a reset, no TIME_WAIT
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass
        raise
    return reader, writer


async def _negotiate(reader, writer, username: str, password: str, timeout: float) -> None:
    writer.write(b"\x05\x01\x02" if username else b"\x05\x01\x00")
    await writer.drain()

    try:
        version, method = await asyncio.wait_for(
            reader.readexactly(2), timeout=timeout
        )
    except (asyncio.TimeoutError, asyncio.IncompleteReadError):
        raise Socks5ClientError("сервер не ответил на приветствие SOCKS5") from None

    if version != 5:
        raise Socks5ClientError(
            f"на порту отвечает не SOCKS5 (версия {version}). "
            f"Возможно, там HTTP-прокси или вообще другая программа"
        )
    if method == 0xFF:
        raise Socks5ClientError("сервер не принял ни один метод аутентификации")

    if method == 0x02:
        user = username.encode("utf-8")[:255]
        secret = password.encode("utf-8")[:255]
        writer.write(
            b"\x01" + bytes([len(user)]) + user + bytes([len(secret)]) + secret
        )
        await writer.drain()
        try:
            _, status = await asyncio.wait_for(
                reader.readexactly(2), timeout=timeout
            )
        except (asyncio.TimeoutError, asyncio.IncompleteReadError):
            raise Socks5ClientError("сервер не ответил на логин/пароль") from None
        if status != 0:
            raise Socks5ClientError("логин или пароль отвергнуты")


async def _connect(reader, writer, host: str, port: int, timeout: float) -> None:
    try:
        raw = host.encode("ascii")
    except UnicodeEncodeError:
        raw = host.encode("idna")
    writer.write(
        b"\x05\x01\x00\x03" + bytes([len(raw)]) + raw + struct.pack("!H", port)
    )
    await writer.drain()

    try:
        head = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
        atyp = head[3]
        if atyp == 0x01:
            await reader.readexactly(6)
        elif atyp == 0x04:
            await reader.readexactly(18)
        elif atyp == 0x03:
            length = (await reader.readexactly(1))[0]
            await reader.readexactly(length + 2)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError):
        raise Socks5ClientError("соединение оборвалось на ответе SOCKS5") from None

    reply = head[1]
    if reply != 0x00:
        raise Socks5ClientError(
            f"SOCKS5 отказал в CONNECT к {host}:{port}: "
            f"{REPLY_MESSAGES.get(reply, f'код {reply}')}"
        )


def _no_time_wait(stream) -> None:
    """SO_LINGER {on, 0} on the socket of `stream` (a StreamWriter or a transport - anything with get_extra_info):
    its close resets the connection instead of leaving it in TIME_WAIT on our side (18.11.2026: the end-to-end
    probes of the chains mod, 3 such GETs per unit every 2 s, kept thousands of loopback TIME_WAIT against the 16k
    ephemeral ports; see bridge._no_time_wait). 19.11.2026: alone it is not enough on the Windows proactor loop
    (see hard_close - it calls this first); chain_runtime._tls_probe also sets it right after the CONNECT."""
    try:
        sock = stream.get_extra_info("socket")
        if sock is not None:
            import os
            import socket
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH" if os.name == "nt" else "ii", 1, 0))
    except Exception:  # noqa: BLE001 - never costs the probe
        pass


def _close_fd(fd: int) -> None:
    """closesocket of a detached handle (the closer threads call it; a test may wrap it). Errors are ignored."""
    try:
        _socket_mod.close(fd)
    except Exception:  # noqa: BLE001
        pass


class _Closer:
    """A small pool of daemon threads that close detached socket handles (hard_close, 19.11.2026). Bounded:
    `threads` threads at most, started on demand (one more only while no started one is idle), and `depth` handles
    waiting at most - a full queue makes hard_close close inline (the caller's thread, as before). Daemon threads: a
    close still blocked in the kernel never holds the process at exit (not a ThreadPoolExecutor - its atexit hook
    joins the workers)."""

    def __init__(self, threads: int, depth: int):
        self._max = max(1, int(threads))
        self._q: "queue.Queue[int]" = queue.Queue(max(1, int(depth)))
        self._lock = threading.Lock()
        self._threads: list = []
        self._idle = 0

    def submit(self, fd: int) -> bool:
        """Queue fd for its close. False - not taken (the queue full, no thread could be started): the caller still
        owns fd and closes it itself."""
        try:
            with self._lock:
                if self._idle <= self._q.qsize() and len(self._threads) < self._max:
                    try:
                        t = threading.Thread(target=self._work, daemon=True,
                                             name=f"hard-close-{len(self._threads) + 1}")
                        t.start()
                        self._threads.append(t)
                        self._idle += 1
                    except Exception:  # noqa: BLE001 - can't start new thread / interpreter shutdown
                        pass
                if not self._threads:
                    return False
                self._q.put_nowait(fd)
            return True
        except Exception:  # noqa: BLE001 - queue.Full
            return False

    def _work(self) -> None:
        while True:
            fd = self._q.get()
            with self._lock:
                self._idle -= 1
            try:
                _close_fd(fd)
            except BaseException:  # noqa: BLE001 - a closer thread never dies of a close
                pass
            finally:
                with self._lock:
                    self._idle += 1


CLOSE_THREADS = 4               # closesocket calls blocked at once before the next handle waits in the queue
CLOSE_QUEUE = 1024              # handles waiting for a closer; beyond that - an inline close
_closer_box: dict = {"closer": None}
_closer_lock = threading.Lock()


def _closer():
    """The process-wide _Closer, made on first use; None - no off-thread close (hard_close closes inline)."""
    with _closer_lock:
        if _closer_box["closer"] is None:
            _closer_box["closer"] = _Closer(CLOSE_THREADS, CLOSE_QUEUE)
        return _closer_box["closer"]


def hard_close(transport) -> None:
    """Close a plain (TCP) transport at once with a reset: SO_LINGER {1, 0} (_no_time_wait), abort(), then the
    socket itself. Used for every probe connection of this module and of chain_runtime (the answer read, a refusal,
    a timeout, a cancelled loser of the staggered probe).

    19.11.2026: SO_LINGER alone did nothing on the Windows proactor loop - its transports call
    shutdown(SHUT_RDWR) before close(), the FIN goes out first and the client end stays in TIME_WAIT anyway
    (netstat, tests/test_host_web_probe_stagger.py). The socket closed here right after abort(): the transport sees
    it closed (fileno -1) and skips the shutdown; its pending reads were cancelled by abort().

    19.11.2026, the close off the loop thread: with ~15.4k of the 16384 ephemeral ports taken, closesocket itself
    blocks for 1-12 s, and inline on the shared probe loop it froze every probe (false failures of live chains).
    Now the handle goes to a closer thread (_Closer) instead:
      1. SO_LINGER {1, 0} on the handle, then abort(): _force_close cancels the pending overlapped read / write
         (CancelIoEx), marks the transport closing (no new read or write is issued after that) and schedules
         _call_connection_lost as a later loop callback. The selector loop removes its reader / writer by the
         cached fd inside abort() too - before step 2.
      2. raw.detach(): the socket object gives the handle up without closing it and reads fileno -1 from then on.
         The later _call_connection_lost sees fileno -1: it skips shutdown(SHUT_RDWR) (no FIN - no TIME_WAIT) and
         its _sock.close() is a no-op on a detached object; any stray use of the object gets fd -1 (an error),
         never the handle. No socket object names the handle any more: nothing else in the process closes it (no
         double close, no ResourceWarning), and Windows does not hand its number out again before our one close -
         so the closer never closes a number already reused by someone else.
      3. A closer thread does the single closesocket of the handle. The linger option belongs to the handle, so it
         is the same reset (RST) as before; the IOCP association ends with it, the cancelled overlapped ops
         complete (aborted) and the proactor drops them from its cache as before.
    The fallback is the close inline, as before: no detach() on the object, no closer (a thread could not be
    started, interpreter shutdown) or its queue full (then the detached handle is closed here). A second hard_close
    of the same transport (_tls_probe) sees fileno -1 and does nothing more. A close that raises is ignored."""
    if transport is None:
        return
    _no_time_wait(transport)
    try:
        transport.abort()
    except Exception:  # noqa: BLE001
        pass
    raw = getattr(transport, "_sock", None)            # the proactor / selector transports keep it there
    try:
        if raw is None or raw.fileno() == -1:
            return
    except Exception:  # noqa: BLE001
        return
    try:
        closer = _closer()
    except Exception:  # noqa: BLE001
        closer = None
    fd = None
    if closer is not None and callable(getattr(raw, "detach", None)):
        try:
            fd = raw.detach()
        except Exception:  # noqa: BLE001
            fd = None
    if fd is None or fd == -1:
        try:
            if raw.fileno() != -1:
                raw.close()                             # the fallback: inline, as before
        except Exception:  # noqa: BLE001
            pass
        return
    if not closer.submit(fd):
        _close_fd(fd)                                   # not taken: the handle is ours alone, close it here


async def http_get_via_socks5(
    socks_host: str,
    socks_port: int,
    host: str,
    port: int,
    path: str,
    *,
    username: str = "",
    password: str = "",
    timeout: float = 20.0,
) -> tuple[str, str]:
    """GET через SOCKS5. Возвращает ``(строка статуса, тело)``."""
    reader, writer = await open_via_socks5(
        socks_host, socks_port, host, port,
        username=username, password=password, timeout=timeout,
    )
    try:
        return await _http_exchange(reader, writer, host, path, timeout)
    finally:
        hard_close(writer.transport)   # the answer is read (or given up): a reset (was _no_time_wait + close)
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


async def _http_exchange(reader, writer, host: str, path: str, timeout: float):
    writer.write(
        (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            "User-Agent: vless2socks\r\n"
            "Accept: */*\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
    )
    await writer.drain()

    try:
        raw = await asyncio.wait_for(reader.read(65536), timeout=timeout)
    except asyncio.TimeoutError:
        raise Socks5ClientError("цель не ответила на HTTP-запрос") from None
    while raw and b"\r\n\r\n" not in raw:
        try:
            more = await asyncio.wait_for(reader.read(65536), timeout=timeout)
        except asyncio.TimeoutError:
            break
        if not more:
            break
        raw += more

    if not raw:
        raise Socks5ClientError("туннель открылся, но ответа не пришло")

    head, _, body = raw.partition(b"\r\n\r\n")
    try:
        from . import wg_clock_guard
        wg_clock_guard.record_http_head(host, head)
    except Exception:  # noqa: BLE001 - never breaks HTTP probes
        pass
    status = head.split(b"\r\n", 1)[0].decode("latin-1").strip()
    return status, body.decode("utf-8", "replace").strip()
