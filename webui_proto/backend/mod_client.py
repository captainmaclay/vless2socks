"""Client of the chains mod control port (mods/chains/chains_console.py ChainsConsole.control_reply).

127.0.0.1:10196 (env V2S_MOD_PORT_CHAINS overrides); one text line in, one line out, one connection per request.
Blocking socket calls: never call these from the asyncio event loop thread (use asyncio.to_thread / run_in_threadpool).

Verbs: PING, VERSION, SHOW, QUIT, REFRESH, FOCUS <cid>, NEW <app sys> <sid>, START <cid>, STOP <cid>, STATE (json),
RESTART <cid>... (json), LOG [n] (json), CHECK <cid> <index> (json, blocks for the probe), VIEWS / VIEW <cid> (json), EVENT <name> <json>.
"""

from __future__ import annotations

import json
import os
import socket
from typing import Any, Optional

DEFAULT_PORT = 10196
PORT_ENV = "V2S_MOD_PORT_CHAINS"
CONNECT_S = 2.0                    # 17.11.2026: 0.5 / 3.0 s - a live mod under load (40 probe threads, the GIL) was
READ_S = 6.0                       # taken for a dead one: the false "Служба Цепочки не запущена" banner
VIEWS_S = 8.0                      # VIEWS builds the view of every card
CHECK_S = 45.0                     # CHECK waits for the probe of the chain
MAX_REPLY = 32 * 1024 * 1024


def default_port() -> int:
    try:
        return int(os.environ.get(PORT_ENV) or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


class ModError(RuntimeError):
    """The mod is not reachable / did not answer. ``refused``: the connection could not be made - nothing listens
    on the port, the mod is gone (ConnectionRefusedError; on Windows a closed localhost port answers RST only after
    ~2.5 s of SYN retries, so a connect timeout means the same: the kernel accepts for a live mod however busy it
    is). Otherwise (refused False) the mod took the connection but timed out / broke the reply: alive but busy."""

    def __init__(self, msg: str = "", refused: bool = False) -> None:
        super().__init__(msg)
        self.refused = refused


class ModClient:
    def __init__(self, host: str = "127.0.0.1", port: Optional[int] = None, connect_s: float = CONNECT_S,
                 read_s: float = READ_S) -> None:
        self.host = host
        self.port = int(port or default_port())
        self.connect_s = connect_s
        self.read_s = read_s

    # ── raw ──
    def request(self, line: str, timeout: Optional[float] = None) -> str:
        """One line -> the reply line (stripped). ModError when the mod is down (refused=True) / silent."""
        try:
            s = socket.create_connection((self.host, self.port), timeout=self.connect_s)
        except OSError as e:
            raise ModError(f"{type(e).__name__}: {e}", refused=True) from None
        try:
            with s:
                s.settimeout(timeout or self.read_s)
                s.sendall((line.strip() + "\n").encode("utf-8"))
                buf = bytearray()
                while not buf.endswith(b"\n") and len(buf) < MAX_REPLY:
                    chunk = s.recv(262144)
                    if not chunk:
                        break
                    buf += chunk
        except OSError as e:
            raise ModError(f"{type(e).__name__}: {e}") from None
        if not buf:
            raise ModError("empty reply")
        return buf.decode("utf-8", errors="replace").strip()

    def request_json(self, line: str, timeout: Optional[float] = None) -> Any:
        reply = self.request(line, timeout)
        try:
            return json.loads(reply)
        except ValueError:
            raise ModError(f"not json: {reply[:120]}") from None

    # ── verbs ──
    def ping(self) -> bool:
        try:
            return self.request("PING", timeout=1.0) == "OK"
        except ModError:
            return False

    def version(self) -> Optional[str]:
        try:
            return self.request("VERSION", timeout=1.0) or None
        except ModError:
            return None

    def refresh(self) -> bool:
        try:
            return self.request("REFRESH", timeout=1.0) == "OK"
        except ModError:
            return False

    def focus(self, cid: str) -> bool:
        return self.request(f"FOCUS {cid}", timeout=1.0) == "OK"

    def show(self) -> bool:
        return self.request("SHOW", timeout=1.0) == "OK"

    def show_tk(self) -> bool:
        """SHOW_TK: the old (Tk) view of the tab (SHOW opens this web window when it is the default)."""
        return self.request("SHOW_TK", timeout=1.0) == "OK"

    def start(self, cid: str) -> str:
        """"" - ok, else the error text (ERR ...)."""
        return _ok_or_err(self.request(f"START {cid}"))

    def stop(self, cid: str) -> str:
        return _ok_or_err(self.request(f"STOP {cid}"))

    def state(self) -> dict:
        d = self.request_json("STATE")
        return d if isinstance(d, dict) else {}

    def views(self) -> list:
        d = self.request_json("VIEWS", timeout=VIEWS_S)
        if not isinstance(d, dict) or not d.get("ok"):
            raise ModError(str((d or {}).get("error") if isinstance(d, dict) else "bad VIEWS"))
        return [v for v in d.get("views") or [] if isinstance(v, dict)]

    def view(self, cid: str) -> Optional[dict]:
        d = self.request_json(f"VIEW {cid}")
        return d.get("view") if isinstance(d, dict) and d.get("ok") else None

    def check(self, cid: str, index: int = -1, timeout: float = CHECK_S) -> dict:
        """CHECK <cid> <index> (-1 - the whole chain): blocks for the probe -> {"ok": bool, "error"?}."""
        d = self.request_json(f"CHECK {cid} {int(index)}", timeout=timeout)
        return d if isinstance(d, dict) else {"ok": False, "error": "bad reply"}

    def restart(self, cids: list) -> dict:
        """RESTART <cid> ...: the mod starts the xray of these chains again on its next step (the speed preset of ⚙
        applied now) -> {"ok": bool, "queued": [cid], "unknown": [cid]}; an older mod answers UNKNOWN ->
        {"ok": False, "error": "unknown verb"}."""
        ids = [str(c) for c in cids if str(c or "").strip()]
        if not ids:
            return {"ok": True, "queued": [], "unknown": []}
        reply = self.request("RESTART " + " ".join(ids))
        if reply.strip() == "UNKNOWN":
            return {"ok": False, "error": "unknown verb"}
        try:
            d = json.loads(reply)
        except ValueError:
            return {"ok": False, "error": reply or "нет ответа"}
        return d if isinstance(d, dict) else {"ok": False, "error": "bad reply"}

    def log(self, n: int = 50) -> list:
        d = self.request_json(f"LOG {int(n)}")
        return list(d.get("lines") or []) if isinstance(d, dict) else []


def _ok_or_err(reply: str) -> str:
    if reply == "OK":
        return ""
    if reply.startswith("ERR"):
        return reply[3:].strip() or "ошибка"
    return reply or "нет ответа"
