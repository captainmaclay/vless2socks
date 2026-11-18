"""Client of the host's IPC for mod "chains" (MODS_CONTRACT.md "# Mod chains": NODE_LIST, NODE_START,
NODE_RESTART, NODE_CONF, NODE_CHAIN_BRIDGE, NODE_RESERVE, NODE_DELETE, REFRESH).

One line out, one JSON line back. None = the host is not running (or does not know the command: UNKNOWN).
The port is the host's (vless2socks.ipc_server.DEFAULT_IPC_PORT: 10199 or V2S_IPC_PORT of an isolated run).
The transport is injectable: tests pass a fake `send(line, timeout) -> Optional[str]` and never touch the real port.
NODE_CONF answers hold the proxy URL (secrets): never log them. Never call these from the Tk thread.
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
            return {"ok": False, "error": reply[:200]}
        return data if isinstance(data, dict) else {"ok": False, "error": str(reply)[:200]}

    def node_list(self) -> Optional[list[dict]]:
        """NODE_LIST: the host's proxies (sid, port, name, running, transitioning, proto, groups, workspaces);
        None when the host is down / refused."""
        data = self.request_json("NODE_LIST")
        if not data or not data.get("ok") or not isinstance(data.get("nodes"), list):
            return None
        return [n for n in data["nodes"] if isinstance(n, dict)]

    def node_start(self, port: int) -> Optional[dict]:
        return self.request_json(f"NODE_START {int(port)}")

    def node_stop(self, port: int) -> Optional[dict]:
        return self.request_json(f"NODE_STOP {int(port)}")

    def node_restart(self, port: int) -> Optional[dict]:
        """NODE_RESTART <port>: the exit node after a (re)start of its chain (exit-node mode: its WireGuard session
        to the bridge port died with the old chain process). The host ignores it while the node is transitioning."""
        return self.request_json(f"NODE_RESTART {int(port)}")

    def node_conf(self, sid: str) -> Optional[dict]:
        """NODE_CONF <sid> -> {"ok", "sid", "name", "proto", "url"}; None - the host is down or older (no command),
        {"ok": false, "error": "no such node"} - the host has no such proxy."""
        sid = str(sid or "").strip()
        if not sid or any(c.isspace() for c in sid):
            return {"ok": False, "error": "bad sid"}
        reply = self.request_json(f"NODE_CONF {sid}")
        # the host is busy (17.11.2026: CPU 100 %, the GUI thread did not answer within the timeout / "gui busy"):
        # the last good answer for this node - else every chain with a node hop fails with "нет данных прокси от
        # vless2socks" (chain-26 WorkProxy :1030 was down for minutes). "no such node" is never covered up.
        cache = self.__dict__.setdefault("_conf_cache", {})
        if isinstance(reply, dict) and reply.get("ok"):
            cache[sid] = reply
        elif (reply is None or "busy" in str(reply.get("error") or "")) and sid in cache:
            return dict(cache[sid])
        return reply

    def node_chain_bridge(self, sid: str, cid: str, port: int) -> Optional[dict]:
        """NODE_CHAIN_BRIDGE <sid> <chain id> <port> (exit-node mode: the node rides the chain On-Bridge through the
        bridge port; the host restarts it when it runs); cid "-" and port 0 clear it. None - the host is down;
        {"ok": false, "old": true, ...} - the host is older and has no such command (UNKNOWN)."""
        sid, cid = str(sid or "").strip(), str(cid or "").strip() or "-"
        if not sid or any(c.isspace() for c in sid + cid):
            return {"ok": False, "error": "bad sid"}
        reply = self.request(f"NODE_CHAIN_BRIDGE {sid} {cid} {int(port)}")
        if reply is None:
            return None
        if reply.strip() == "UNKNOWN":
            return {"ok": False, "old": True, "error": "UNKNOWN"}
        try:
            data = json.loads(reply)
        except ValueError:
            return {"ok": False, "error": reply[:200]}
        return data if isinstance(data, dict) else {"ok": False, "error": str(reply)[:200]}

    def clear_chain_bridge(self, sid: str) -> Optional[dict]:
        """NODE_CHAIN_BRIDGE <sid> - 0: the node no longer rides a chain."""
        return self.node_chain_bridge(sid, "-", 0)

    def node_reserve(self, sid: str, cid: str = "-") -> Optional[dict]:
        """NODE_RESERVE <sid> <chain id> (fastest favorites with reserved exits, 09.11.2026): the chain reserves
        the WireGuard / AmneziaWG proxy - the host stops its node and refuses to start it; cid "-" (and 0) releases
        it: NODE_RESERVE <sid> - 0. -> {"ok": true} / {"ok": false, "error"}; None - the host is down;
        {"ok": false, "old": true, "error": "UNKNOWN"} - the host is older and has no such command."""
        sid, cid = str(sid or "").strip(), str(cid or "").strip() or "-"
        if not sid or any(c.isspace() for c in sid + cid):
            return {"ok": False, "error": "bad sid"}
        line = f"NODE_RESERVE {sid} - 0" if cid == "-" else f"NODE_RESERVE {sid} {cid}"
        reply = self.request(line)
        if reply is None:
            return None
        if reply.strip() == "UNKNOWN":
            return {"ok": False, "old": True, "error": "UNKNOWN"}
        try:
            data = json.loads(reply)
        except ValueError:
            return {"ok": False, "error": reply[:200]}
        return data if isinstance(data, dict) else {"ok": False, "error": str(reply)[:200]}

    def release_reserve(self, sid: str) -> Optional[dict]:
        """NODE_RESERVE <sid> - 0: the node may start again (it is not started by itself)."""
        return self.node_reserve(sid, "-")

    def node_delete(self, sids: list) -> Optional[dict]:
        """NODE_DELETE <sid> [<sid> ...] (copies of AmneziaWG, 11.11.2026): the host deletes these proxies ->
        {"ok": true, "deleted": [sid], "refused": [{"sid", "reason"}]} / {"ok": false, "error"}; None - the host is
        down or older (UNKNOWN). Deleting many stops their processes: a long timeout."""
        sids = [str(s or "").strip() for s in (sids or [])]
        if not sids or any(not s or any(c.isspace() for c in s) for s in sids):
            return {"ok": False, "error": "bad sid"}
        return self.request_json("NODE_DELETE " + " ".join(sids), timeout=30.0)

    def refresh(self) -> Optional[str]:
        """REFRESH: the host redraws its Overview now."""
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
