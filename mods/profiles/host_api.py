"""Client of the host's IPC (port 10199) for mod "profiles" (MODS_STAGE4_PLAN.md 5.0 / 5.B step 3).

Every call is one line out, one JSON line back. None = the host is not running (or answered nothing);
a host from before stage 4 answers "UNKNOWN" to the node API -> also None for the typed helpers.
The transport is injectable: tests pass a fake `send(line, timeout) -> Optional[str]` and never touch 10199.
Never call these from the Tk thread of the mod: they may wait up to `timeout` seconds.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from vless2socks import ipc_server as _ipc_server
from vless2socks.ipc_server import DEFAULT_IPC_PORT, send_ipc_request

IS_LITE = (
    str(getattr(_ipc_server, "IPC_PORT_VAR", "")).startswith("V2SLITE_")
    or DEFAULT_IPC_PORT == 10299
)
HOST_NAME = "vless2socksLite" if IS_LITE else "vless2socks"
MOD_ID = "profiles"
SERVICES = ("wsl", "work", "system", "telegram")

Send = Callable[[str, float], Optional[str]]


def _default_send(line: str, timeout: float) -> Optional[str]:
    return send_ipc_request(line, port=DEFAULT_IPC_PORT, timeout=timeout)


class HostAPI:
    def __init__(self, send: Optional[Send] = None, timeout: float = 6.0, mod_id: str = MOD_ID) -> None:
        self._send = send or _default_send
        self.timeout = timeout
        self.mod_id = mod_id

    # ── transport ──
    def request(self, line: str, timeout: Optional[float] = None) -> Optional[str]:
        """The raw one-line reply, None when the host is down."""
        try:
            reply = self._send(line, self.timeout if timeout is None else timeout)
        except OSError:
            return None
        return reply or None

    def request_json(self, line: str, timeout: Optional[float] = None) -> Optional[dict]:
        """The JSON reply as a dict; None when the host is down or does not know the command (UNKNOWN);
        a non-JSON answer becomes {"ok": False, "error": <text>}."""
        reply = self.request(line, timeout)
        if reply is None or reply.strip() == "UNKNOWN":
            return None
        try:
            data = json.loads(reply)
        except ValueError:
            return {"ok": False, "error": reply}
        return data if isinstance(data, dict) else {"ok": False, "error": reply}

    # ── node API ──
    def node_list(self) -> Optional[list[dict]]:
        """NODE_LIST: the host's nodes (dicts with sid, port, listen, name, running, system_proxy, ...);
        None when the host is down / refused."""
        data = self.request_json("NODE_LIST")
        if not data or not data.get("ok") or not isinstance(data.get("nodes"), list):
            return None
        return [n for n in data["nodes"] if isinstance(n, dict)]

    def node_check_ip(self, port: int, bridge: bool = False) -> Optional[dict]:
        return self.request_json(f"NODE_CHECK_IP {int(port)}" + (" bridge" if bridge else ""))

    def node_set_on_bridge(self, sid: str, on: bool) -> Optional[dict]:
        return self.request_json(f"NODE_SET_ON_BRIDGE {sid} {1 if on else 0}")

    def node_show(self, port: int) -> Optional[dict]:
        return self.request_json(f"NODE_SHOW {int(port)}")

    def node_bridge_setup(self, port: int) -> Optional[dict]:
        return self.request_json(f"NODE_BRIDGE_SETUP {int(port)}")

    def node_start(self, port: int) -> Optional[dict]:
        return self.request_json(f"NODE_START {int(port)}")

    def node_stop(self, port: int) -> Optional[dict]:
        return self.request_json(f"NODE_STOP {int(port)}")

    def node_restart(self, port: int) -> Optional[dict]:
        return self.request_json(f"NODE_RESTART {int(port)}")

    def services_restart(self, which: str) -> Optional[dict]:
        if which not in SERVICES:
            raise ValueError(which)
        return self.request_json(f"SERVICES_RESTART {which}")

    # ── pushes ──
    def mod_cards(self, line: str) -> Optional[dict]:
        """MOD_CARDS <mod> <json line>."""
        return self.request_json(f"MOD_CARDS {self.mod_id} {line}", timeout=4.0)

    def mod_node_tags(self, line: str) -> Optional[dict]:
        """MOD_NODE_TAGS <mod> <json line> (must carry "complete": true - the host refuses it otherwise)."""
        return self.request_json(f"MOD_NODE_TAGS {self.mod_id} {line}", timeout=4.0)

    def refresh(self) -> Optional[str]:
        """REFRESH: the host redraws now (e.g. ⇅ changed in the console)."""
        return self.request("REFRESH", timeout=2.0)


def node_port(node: dict) -> Optional[int]:
    """Port of a NODE dict: "port" when given, else the end of "listen"."""
    try:
        if node.get("port") not in (None, ""):
            return int(node["port"])
        return int(str(node.get("listen", "")).rsplit(":", 1)[1])
    except (IndexError, ValueError, TypeError):
        return None


def by_port(nodes: Optional[list], port: Any) -> Optional[dict]:
    """The node on `port` from a NODE_LIST (None for no port / no list / no such node)."""
    if port is None or not nodes:
        return None
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    return next((n for n in nodes if node_port(n) == port), None)


def ok(reply: Optional[dict]) -> bool:
    return bool(reply and reply.get("ok"))


def error_of(reply: Optional[dict], down: Optional[str] = None) -> str:
    """'' for an ok reply, else the reason (down when the host did not answer)."""
    if reply is None:
        return f"{HOST_NAME} не запущен" if down is None else down
    if reply.get("ok"):
        return ""
    return str(reply.get("error") or "ошибка")
