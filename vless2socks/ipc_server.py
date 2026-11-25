"""Inter-Process Communication (IPC) for Single-Instance GUI Management.

Ensures only one GUI instance runs, allows newly launched shortcuts/scripts
to bring the existing window to the foreground, and detects/cleans up hung instances.
"""

from __future__ import annotations

import os
import re
import socket
import sys
import threading
import time
from typing import Callable, Optional

from .logging_setup import get_logger
from .tunnel_probe import DaemonPool

log = get_logger("vless2socks.ipc")

IPC_PORT_VAR = "V2S_IPC_PORT"


def env_port(name: str, default: Optional[int]) -> Optional[int]:
    """Port from environment variable ``name``, else ``default``. A bad value is an error, never the default: a run
    meant to be isolated must not fall through to the ports of the running app."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    if not raw.isdigit() or not 1 <= int(raw) <= 65535:
        raise ValueError(f"{name}={raw!r}: expected a port 1..65535")
    return int(raw)


def mod_port_var(mod_id: str) -> str:
    """Variable that overrides a mod's control port: V2S_MOD_PORT_PROFILES for mod "profiles"."""
    return "V2S_MOD_PORT_" + re.sub(r"[^A-Z0-9]", "_", mod_id.upper())


DEFAULT_IPC_PORT = env_port(IPC_PORT_VAR, 10199)
# NODE_SET_ON_BRIDGE <Proxy-n> <0|1> - On-Bridge of a node by its service name (REPIN_SPEC step 2, SPEC 15)
# MOD_HELLO <id> <api>, MOD_LIST - mods ask the host's API / app version and the installed mods (MODS_CONTRACT.md)
# MOD_CARDS <id> <json>, MOD_NODE_TAGS <id> <json> - a mod pushes its overview cards / node tags (MODS_CONTRACT.md
# Stage 3, MODS_STAGE4_PLAN.md 5.0); the JSON has spaces: args = [id, the whole rest of the line]
# NODE_LIST, NODE_CHECK_IP <port> [bridge], NODE_SHOW|NODE_BRIDGE_SETUP|NODE_START|NODE_STOP|NODE_RESTART <port>,
# SERVICES_RESTART <wsl|work|system|telegram> - the node API mods use (MODS_STAGE4_PLAN.md 5.0)
# NODE_CONF <Proxy-n> - the proxy link of a node by its service name (mod "chains": hops 2..N); the reply holds
# secrets, so the command is QUIET and the link is never logged (MODS_CONTRACT.md "Mod chains", Host)
# NODE_CHAIN_BRIDGE <Proxy-n> <chain-N> <port> | <Proxy-n> - 0 - the node rides a chain on its own socket (exit
# node of the mod "chains": bridgeVia = 127.0.0.1:<port>, strict); "- 0" clears it (MODS_CONTRACT.md "Exit node")
# NODE_RESERVE <Proxy-n> <chain-N> [<chain name>] | <Proxy-n> - 0 - the chain reserves the WireGuard / AmneziaWG node
# for its exit: the node is stopped and may not be started by anyone until "- 0" releases it (MODS_CONTRACT.md
# "Fastest favorites with reserved exits"); the chain name is the rest of the line (spaces kept)
# NODE_DELETE <Proxy-n> [<Proxy-n> ...] - delete these proxies (mod "chains": copies of AmneziaWG); protected and
# reserved nodes are refused, at least one proxy stays (MODS_CONTRACT.md "Mod chains")
# ONBRIDGE_MIGRATE [--dry-run] - move the classic On-Bridge proxies to their service chains (stage 2, onbridge_migrate.py;
# backup first, instances.json saved by the GUI); --dry-run - the plan only. The reply is JSON (use send_ipc_request)
# Any other command goes to on_other(name, raw line): the host relays the names mods list in their manifests
# ("ipc_commands", e.g. GET_SYSTEM_PROFILES / SP_* of mod "profiles") to the mod; None -> UNKNOWN.
COMMANDS_WITH_ARGS = ("NODE_SET_ON_BRIDGE", "MOD_HELLO", "MOD_LIST", "MOD_CARDS", "MOD_NODE_TAGS",
                      "NODE_LIST", "NODE_CHECK_IP", "NODE_SHOW", "NODE_BRIDGE_SETUP", "NODE_START", "NODE_STOP",
                      "NODE_RESTART", "SERVICES_RESTART", "NODE_CONF", "NODE_CHAIN_BRIDGE",
                      "NODE_RESERVE", "ONBRIDGE_MIGRATE", "NODE_DELETE", "WEB")
# WEB <json> - the main window web UI (host_web/): {"op": "<tab>.<name>", "args": {...}, "token"?: ...} -> JSON
# commands whose last argument is the rest of the line (spaces kept): name -> number of args
REST_OF_LINE = {"MOD_CARDS": 2, "MOD_NODE_TAGS": 2, "NODE_RESERVE": 3, "WEB": 1}
# pushed every 15 s by the mods: not worth a log line each; NODE_CONF - its reply holds the proxy link (secrets)
QUIET_COMMANDS = ("MOD_CARDS", "MOD_NODE_TAGS", "NODE_LIST", "NODE_CONF", "WEB")
# a client has this long to send its line; the reply may take longer: a relayed command waits for the mod up
# to 30 s, then the reply (up to 4 MB) still has to be written
READ_TIMEOUT_S = 2.0
REPLY_TIMEOUT_S = 35.0
# longest request line read (MOD_CARDS JSON <= 256 KB plus the command and the mod id)
MAX_LINE_BYTES = 256 * 1024 + 1024
# 19.11.2026 (threads / TIME_WAIT): the connections are served by one bounded pool of daemon threads that are reused
# (it was a daemon thread made and ended per connection). IPC_WORKERS - connections handled at once: far above what runs together
# (mods' pushes every 15 s, the web UI's WEB calls, a relayed command waiting up to 30 s for its mod); more wait in
# the pool's queue, accepted. After the reply the server waits up to CLOSE_GRACE_S for the client to close first
# (every client here reads its one line and closes at once), so the TIME_WAIT stays on the client's ephemeral port,
# not on the server; a client that waits for the server's close instead gets it after CLOSE_GRACE_S. No SO_LINGER 0
# here: an RST could reach a client before it has read the reply (on Windows its unread data is then lost).
IPC_WORKERS = 32
CLOSE_GRACE_S = 0.3


def send_ipc_command(cmd: str, port: int = DEFAULT_IPC_PORT, timeout: float = 1.5) -> Optional[str]:
    """Sends an IPC command to the running instance. Returns response or None."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(f"{cmd.strip()}\n".encode("utf-8"))
            resp = s.recv(1024)
            return resp.decode("utf-8", errors="replace").strip()
    except (OSError, socket.timeout):
        return None


def send_ipc_request(cmd: str, port: int = DEFAULT_IPC_PORT, timeout: float = 10.0) -> Optional[str]:
    """Like send_ipc_command, but reads the whole one-line answer (a JSON reply can be longer than 1 KB).
    None when no instance answers."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(f"{cmd.strip()}\n".encode("utf-8"))
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
            return buf.decode("utf-8", errors="replace").strip()
    except (OSError, socket.timeout):
        return None


def request_show_running_instance(port: int = DEFAULT_IPC_PORT) -> bool:
    """Tells the running instance to restore and show its window. Returns True if handled."""
    resp = send_ipc_command("SHOW", port=port, timeout=1.5)
    return resp == "OK"


class SingleInstanceIpcServer:
    """Local TCP server for single instance management and remote GUI actions."""

    def __init__(
        self,
        port: int = DEFAULT_IPC_PORT,
        on_show: Optional[Callable[[], None]] = None,
        on_restart: Optional[Callable[[], None]] = None,
        on_refresh: Optional[Callable[[], None]] = None,
        on_command: Optional[Callable[[str, list], str]] = None,
        on_other: Optional[Callable[[str, str], Optional[str]]] = None,
    ) -> None:
        self.port = port
        self.on_show = on_show
        self.on_restart = on_restart
        self.on_refresh = on_refresh
        # Commands with arguments (SystemProfile: GET_SYSTEM_PROFILES, SP_SET_EMAIL, SP_PIN, SP_UNPIN):
        # on_command(NAME, args as sent - not upper-cased) -> one-line reply
        self.on_command = on_command
        # any other command: on_other(NAME, the raw line) -> one-line reply, None -> UNKNOWN (mods' IPC relay)
        self.on_other = on_other
        self._server_sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._pool: Optional[DaemonPool] = None
        self._running = False

    def start(self) -> bool:
        """Binds to 127.0.0.1:port and starts the listener thread."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", self.port))
            sock.listen(5)
            self._server_sock = sock
            if self._pool is None:
                self._pool = DaemonPool(IPC_WORKERS, "IpcClient")
            self._running = True
            self._thread = threading.Thread(target=self._serve, name="IpcServerThread", daemon=True)
            self._thread.start()
            log.info(f"IPC Server listening on 127.0.0.1:{self.port}")
            return True
        except Exception as e:
            log.warning(f"Failed to start IPC Server on port {self.port}: {e}")
            return False

    def stop(self) -> None:
        self._running = False
        if self._server_sock:
            try:
                self._server_sock.close()
            except Exception:
                pass
            self._server_sock = None
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown()                 # connections already taken are still answered

    def _serve(self) -> None:
        while self._running and self._server_sock:
            try:
                conn, _ = self._server_sock.accept()
            except Exception:
                break
            pool = self._pool
            try:
                if pool is None:
                    raise RuntimeError("stopped")
                pool.submit(self._handle_client, conn)
            except RuntimeError:            # stopped meanwhile (the pool is shut): drop the connection
                try:
                    conn.close()
                except OSError:
                    pass
                break

    @staticmethod
    def _close_after_reply(conn: socket.socket) -> None:
        """Wait (up to CLOSE_GRACE_S) for the client's close before ours: the side that closes first keeps the
        TIME_WAIT, so it stays with the client. Anything the client still sends is read and dropped."""
        deadline = time.monotonic() + CLOSE_GRACE_S
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                conn.settimeout(left)
                if not conn.recv(4096):
                    break
        except OSError:                     # timeout, or the client reset the connection
            pass

    @staticmethod
    def _read_line(conn: socket.socket) -> str:
        """One request line (up to MAX_LINE_BYTES): reads until the newline, the peer's close or the limit;
        a line over the limit is cut there (its JSON then fails to parse and is refused)."""
        buf = b""
        while b"\n" not in buf and len(buf) <= MAX_LINE_BYTES:
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
        return buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()

    def _handle_client(self, conn: socket.socket) -> None:
        try:
            with conn:
                conn.settimeout(READ_TIMEOUT_S)
                data = self._read_line(conn)
                if not data:
                    return
                conn.settimeout(REPLY_TIMEOUT_S)
                self._answer(conn, data)
                self._close_after_reply(conn)
        except Exception:
            pass

    def _answer(self, conn: socket.socket, data: str) -> None:
        """One request line -> its one-line reply sent on conn (an exception goes to _handle_client)."""
        cmd = data.upper()
        name, *args = data.split()
        name = name.upper()
        if name in REST_OF_LINE:
            args = data.split(None, REST_OF_LINE[name])[1:]
        if name in COMMANDS_WITH_ARGS:
            if name not in QUIET_COMMANDS:
                log.info(f"Received IPC command: {name}")
            reply = '{"ok": false, "error": "not supported"}'
            if self.on_command:
                try:
                    reply = self.on_command(name, args)
                except Exception as e:
                    log.warning(f"Error in on_command {name}: {e}")
                    reply = '{"ok": false, "error": "internal error"}'
            conn.sendall(f"{reply}\n".encode("utf-8"))
        elif cmd == "SHOW":
            log.info("Received IPC command: SHOW")
            if self.on_show:
                try:
                    self.on_show()
                except Exception as e:
                    log.warning(f"Error in on_show: {e}")
            conn.sendall(b"OK\n")
        elif cmd == "RESTART":
            log.info("Received IPC command: RESTART")
            if self.on_restart:
                try:
                    self.on_restart()
                except Exception as e:
                    log.warning(f"Error in on_restart: {e}")
            conn.sendall(b"OK\n")
        elif cmd in ("REFRESH", "UPDATE_CLAUDE", "UPDATE_VENDOR_C"):
            log.info(f"Received IPC command: {cmd}")
            if self.on_refresh:
                try:
                    self.on_refresh()
                except Exception as e:
                    log.warning(f"Error in on_refresh: {e}")
            conn.sendall(b"OK\n")
        elif cmd == "PING":
            conn.sendall(b"PONG\n")
        else:
            reply = None
            if self.on_other:
                try:
                    reply = self.on_other(name, data)
                except Exception as e:
                    log.warning(f"Error in on_other {name}: {e}")
                    reply = None
            conn.sendall(f"{reply if reply else 'UNKNOWN'}\n".encode("utf-8"))
