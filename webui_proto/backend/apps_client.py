"""Client of the control port of the mod "apps" (mods/apps/apps_console.py control_reply + apps_web.py).

127.0.0.1:10197 (env V2S_MOD_PORT_APPS overrides); one line in, one line out, one connection per request. Blocking:
never call from the asyncio loop thread. Only `WEB <json>` (state / log / task / traffic / update) and PING are used;
an older mod answers WEB with UNKNOWN -> AppsModOld (the web shows "нужен перезапуск мода").
"""

from __future__ import annotations

import json
import os
import socket
from typing import Any, Optional

DEFAULT_PORT = 10197
PORT_ENV = "V2S_MOD_PORT_APPS"
CONNECT_S = 0.5
READ_S = 3.0
MAX_REPLY = 8 * 1024 * 1024


def default_port() -> int:
    try:
        return int(os.environ.get(PORT_ENV) or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


class AppsModError(RuntimeError):
    """The mod is not reachable / did not answer."""


class AppsModOld(AppsModError):
    """The running mod does not know WEB (started before the web view): restart it to get the runtime in the web."""


class AppsModRefused(AppsModError):
    def __init__(self, text: str, code: str = "") -> None:
        super().__init__(text)
        self.code = code


class AppsModClient:
    def __init__(self, host: str = "127.0.0.1", port: Optional[int] = None, connect_s: float = CONNECT_S,
                 read_s: float = READ_S, send=None) -> None:
        self.host = host
        self.port = int(port or default_port())
        self.connect_s = connect_s
        self.read_s = read_s
        self._send = send                          # tests: line -> reply (None = silent)

    def request(self, line: str, timeout: Optional[float] = None) -> str:
        if self._send is not None:
            reply = self._send(line)
            if reply is None:
                raise AppsModError("no reply")
            return str(reply).strip()
        try:
            with socket.create_connection((self.host, self.port), timeout=self.connect_s) as s:
                s.settimeout(timeout or self.read_s)
                s.sendall((line.strip() + "\n").encode("utf-8"))
                buf = bytearray()
                while not buf.endswith(b"\n") and len(buf) < MAX_REPLY:
                    chunk = s.recv(262144)
                    if not chunk:
                        break
                    buf += chunk
        except OSError as e:
            raise AppsModError(f"{type(e).__name__}: {e}") from None
        if not buf:
            raise AppsModError("empty reply")
        return buf.decode("utf-8", errors="replace").strip()

    def ping(self) -> bool:
        try:
            return self.request("PING", timeout=1.0) == "OK"
        except AppsModError:
            return False

    def web(self, op: str, timeout: Optional[float] = None, **args: Any) -> dict:
        reply = self.request("WEB " + json.dumps({"op": op, "args": args}, ensure_ascii=False), timeout)
        if reply.upper() == "UNKNOWN":
            raise AppsModOld("мод «Приложения» старой версии - нужен его перезапуск")
        try:
            d = json.loads(reply)
        except ValueError:
            raise AppsModError(f"not json: {reply[:120]}") from None
        if not isinstance(d, dict):
            raise AppsModError("bad reply")
        if not d.get("ok"):
            raise AppsModRefused(str(d.get("error") or "ошибка"), str(d.get("code") or ""))
        d.pop("ok", None)
        return d
