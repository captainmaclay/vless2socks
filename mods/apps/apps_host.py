"""Client of the host's IPC for mod "apps" (MODS_CONTRACT.md stage 4: NODE_LIST, NODE_START, NODE_SHOW, REFRESH).

One line out, one JSON line back. None = the host is not running (or does not know the command: UNKNOWN).
The port is the host's (vless2socks.ipc_server.DEFAULT_IPC_PORT: 10199 or V2S_IPC_PORT of an isolated run).
The transport is injectable: tests pass a fake `send(line, timeout) -> Optional[str]` and never touch the real port.
Never call these from the Tk thread: they may wait up to `timeout` seconds.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from vless2socks.ipc_server import DEFAULT_IPC_PORT, send_ipc_request

Send = Callable[[str, float], Optional[str]]


def _default_send(line: str, timeout: float) -> Optional[str]:
    return send_ipc_request(line, port=DEFAULT_IPC_PORT, timeout=timeout)


class HostAPI:
    def __init__(self, send: Optional[Send] = None, timeout: float = 6.0) -> None:
        self._send = send or _default_send
        self.timeout = timeout

    def request(self, line: str, timeout: Optional[float] = None) -> Optional[str]:
        try:
            reply = self._send(line, self.timeout if timeout is None else timeout)
        except OSError:
            return None
        return reply or None

    def request_json(self, line: str, timeout: Optional[float] = None) -> Optional[dict]:
        reply = self.request(line, timeout)
        if reply is None or reply.strip() == "UNKNOWN":
            return None
        try:
            data = json.loads(reply)
        except ValueError:
            return {"ok": False, "error": reply}
        return data if isinstance(data, dict) else {"ok": False, "error": reply}

    def node_list(self) -> Optional[list[dict]]:
        """NODE_LIST: the host's proxies (sid, port, name, running, transitioning, proto, groups, workspaces, ...);
        None when the host is down / refused."""
        data = self.request_json("NODE_LIST")
        if not data or not data.get("ok") or not isinstance(data.get("nodes"), list):
            return None
        return [n for n in data["nodes"] if isinstance(n, dict)]

    def node_start(self, port: int) -> Optional[dict]:
        return self.request_json(f"NODE_START {int(port)}")

    def node_show(self, port: int) -> Optional[dict]:
        return self.request_json(f"NODE_SHOW {int(port)}")

    def refresh(self) -> Optional[str]:
        """REFRESH: the host redraws its Overview now (category "📦 Приложения", the proxy-card menus)."""
        return self.request("REFRESH", timeout=2.0)


def node_port(node: dict) -> Optional[int]:
    """Port of a NODE dict: "port" when given, else the end of "listen"."""
    try:
        if node.get("port") not in (None, ""):
            return int(node["port"])
        return int(str(node.get("listen", "")).rsplit(":", 1)[1])
    except (IndexError, ValueError, TypeError):
        return None


def by_sid(nodes: Optional[list], sid: Any) -> Optional[dict]:
    if not nodes or not sid:
        return None
    return next((n for n in nodes if str(n.get("sid") or "") == sid), None)


def shown_name(node: Optional[dict], sid: str = "") -> str:
    """The user's name of a proxy (NODE "name"), else its service name."""
    if node:
        name = " ".join(str(node.get("name") or "").split())
        if name:
            return name
        return str(node.get("sid") or sid)
    return sid
