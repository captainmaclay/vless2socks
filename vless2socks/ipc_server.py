"""Inter-Process Communication (IPC) for Single-Instance GUI Management.

Ensures only one GUI instance runs, allows newly launched shortcuts/scripts
to bring the existing window to the foreground, and detects/cleans up hung instances.
"""

from __future__ import annotations

import socket
import sys
import threading
import time
from typing import Callable, Optional

from .logging_setup import get_logger

log = get_logger("vless2socks.ipc")

DEFAULT_IPC_PORT = 10199
# SP_SET_NAME <id> <percent-encoded name>, SP_SET_ORDER <id,id,...> - from the Пульт профилей (SPEC 21, 22)
# SP_CHECK_IP <id>, SP_CHECK_IP_BRIDGE <id> - IP check of the pinned node (with its bridge IP) from the Пульт (SPEC 15.4)
# NODE_SET_ON_BRIDGE <Proxy-n> <0|1> - On-Bridge of a node by its service name (REPIN_SPEC step 2, SPEC 15)
# SP_DELETE <id> - delete an unpinned SystemProfile with its set stopped; its tails are removed with a backup (SPEC 7.10)
# MOD_HELLO <id> <api>, MOD_LIST - mods ask the host's API / app version and the installed mods (MODS_CONTRACT.md)
COMMANDS_WITH_ARGS = ("GET_SYSTEM_PROFILES", "SP_SET_EMAIL", "SP_PIN", "SP_UNPIN", "SP_SET_NAME", "SP_SET_ORDER",
                      "SP_CHECK_IP", "SP_CHECK_IP_BRIDGE", "NODE_SET_ON_BRIDGE", "SP_DELETE",
                      "MOD_HELLO", "MOD_LIST")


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
    ) -> None:
        self.port = port
        self.on_show = on_show
        self.on_restart = on_restart
        self.on_refresh = on_refresh
        # Commands with arguments (SystemProfile: GET_SYSTEM_PROFILES, SP_SET_EMAIL, SP_PIN, SP_UNPIN):
        # on_command(NAME, args as sent - not upper-cased) -> one-line reply
        self.on_command = on_command
        self._server_sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False

    def start(self) -> bool:
        """Binds to 127.0.0.1:port and starts the listener thread."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", self.port))
            sock.listen(5)
            self._server_sock = sock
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

    def _serve(self) -> None:
        while self._running and self._server_sock:
            try:
                conn, _ = self._server_sock.accept()
            except Exception:
                break

            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        try:
            with conn:
                conn.settimeout(2.0)
                data = conn.recv(1024).decode("utf-8", errors="replace").strip()
                if not data:
                    return

                cmd = data.upper()
                name, *args = data.split()
                name = name.upper()
                if name in COMMANDS_WITH_ARGS:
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
                    conn.sendall(b"UNKNOWN\n")
        except Exception:
            pass
