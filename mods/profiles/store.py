"""The SystemProfile store of mod "profiles" (MODS_STAGE4_PLAN.md 5.B step 2).

The mod owns system_profiles.json while it runs (it stays at APP_DIR, no format change). Every change is
load -> change -> atomic save -> notify listeners (the cards / tags pushers, the window); no long-lived copy is
ever written back, so a write from outside (agent, scripts' file fallback) is never overwritten with stale data.
A 2 s mtime poll (poll()) tells the console when the file changed outside.

handle_ipc(line) answers the commands the host relays from external scripts (manifest "ipc_commands") with the
same JSON replies the host gave before stage 4 (gui._ipc_sp_apply). Nodes come from the host's NODE_LIST
(host_api.HostAPI) - a running host is needed only for what needs nodes (pin, check IP, the node part of
GET_SYSTEM_PROFILES).

No tkinter here: tested in tests/test_profiles_store.py against a fake host.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

import profile_tails
import system_profiles as sp

# copied into GET_SYSTEM_PROFILES "node" from a NODE_LIST entry (the shape the host gave before stage 4)
NODE_FIELDS = ("name", "running", "healthy", "ip", "country", "system_proxy", "sid", "ip_shown", "ip_at",
               "ip_confirmed", "on_bridge", "bridge")
IPC_COMMANDS = ("GET_SYSTEM_PROFILES", "SP_SET_EMAIL", "SP_PIN", "SP_UNPIN", "SP_SET_NAME", "SP_SET_ORDER",
                "SP_CHECK_IP", "SP_CHECK_IP_BRIDGE", "SP_DELETE", "SP_BACKUP_EXPORT", "SP_BACKUP_IMPORT")


class SetRunning(sp.SystemProfileError):
    """Unpin / delete refused: processes of the profile's set are running (names in .processes)."""

    def __init__(self, pid: int, processes: list):
        super().__init__("running", str(pid))
        self.processes = list(processes)


def _spawn(fn: Callable[[], Any], name: str = "profiles-store") -> None:
    threading.Thread(target=fn, daemon=True, name=name).start()


def _reply(ok: bool, **extra: Any) -> str:
    return json.dumps({"ok": ok, **extra}, ensure_ascii=False)


def reply_of(data: dict, nodes: Optional[list], error: Optional[str] = None) -> dict:
    """GET_SYSTEM_PROFILES: {"ok": True, "profiles": [stored profile + "node"], "error": reason or None};
    "node" is None when the host is down (nodes None) or no node listens on the pinned port."""
    import host_api
    profiles = []
    for p in sp.ordered(data):
        node = host_api.by_port(nodes, p.get("pinned_port"))
        profiles.append({**p, "node": None if node is None else {k: node[k] for k in NODE_FIELDS if k in node}})
    return {"ok": True, "profiles": profiles, "error": error or None}


class Store:
    def __init__(self, host=None, path: Optional[Path] = None, *,
                 running: Optional[Callable[[int], list]] = None,
                 tails_run: Optional[Callable[..., dict]] = None,
                 quick_scan: Optional[Callable[[int], list]] = None,
                 spawn: Callable[..., None] = _spawn,
                 log: Optional[Callable[[str], None]] = None) -> None:
        self.host = host
        self._path = path
        self.running = running or sp.running_set_processes
        self.tails_run = tails_run or profile_tails.run
        self.quick_scan = quick_scan or profile_tails.quick_scan
        self.spawn = spawn
        self.log = log or (lambda msg: None)
        self._lock = threading.RLock()
        self._listeners: list[Callable[[], None]] = []
        self._stamp: Any = "unset"
        self.error = ""                                   # last read error ('' = readable)
        self._tails_busy: set[int] = set()

    # ── file ──
    @property
    def path(self) -> Path:
        return Path(self._path or sp.STORE_FILE)

    def _load(self) -> dict:
        return sp.load(self.path)

    def read(self) -> tuple[dict, str]:
        """(data, error): the file now; a broken file gives an empty store and the reason (never reset)."""
        try:
            data = self._load()
            self.error = ""
            return data, ""
        except Exception as e:
            self.error = f"{self.path}: {e}"
            return sp.empty(), self.error

    def stamp(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def poll(self) -> bool:
        """True when the file changed since the last poll (the first poll is a change)."""
        s = self.stamp()
        if s == self._stamp:
            return False
        self._stamp = s
        return True

    # ── listeners ──
    def add_listener(self, fn: Callable[[], None]) -> None:
        self._listeners.append(fn)

    def notify(self) -> None:
        for fn in list(self._listeners):
            try:
                fn()
            except Exception as e:                        # a broken listener never breaks a change
                self.log(f"store listener: {e}")

    # ── one change ──
    def change(self, fn: Callable[[dict], Any]) -> Any:
        """load -> fn(data) -> save -> notify; fn's result (True when it returned None).
        Raises SystemProfileError("readonly", <reason>) when the file cannot be read, the error of fn / save
        otherwise; the file is then unchanged."""
        with self._lock:
            try:
                data = self._load()
            except Exception as e:
                self.error = f"{self.path}: {e}"
                raise sp.SystemProfileError("readonly", self.error) from None
            self.error = ""
            result = fn(data)
            sp.save(data, self.path)
            self._stamp = self.stamp()                     # our own save is not an outside change
        self.notify()
        return True if result is None else result

    # ── operations (gui.py 7600-7784 before stage 4) ──
    def create(self) -> dict:
        """New SystemProfile with the smallest free number (SPEC 23): a number with tails of an older Profile-N
        on disk is locked ("stuck") and skipped."""
        found: list = []

        def change(d):
            found.clear()
            while True:
                pid = sp.free_id(d)
                tails = self.quick_scan(pid)
                if not tails:
                    return sp.create(d, pid=pid)
                sp.lock_id(d, pid, "stuck", [{**tl, "note": tl.get("note") or "найдено до выдачи номера"}
                                             for tl in tails])
                found.append((pid, tails))

        profile = self.change(change)
        for pid, tails in found:
            try:
                profile_tails.log_result(pid, {"state": "stuck", "tails": tails, "checked_at": int(time.time())},
                                         "найдено на диске при создании профиля - номер пропущен")
            except OSError:
                pass
            self.log(f"🧹 number {pid} skipped: {len(tails)} tail(s) of an older Profile-{pid} on disk")
        self.log(f"🧩 created Profile-{profile['id']} (№ {profile['logical']})")
        return profile

    def set_logical(self, pid: int, text: Any) -> dict:
        """№ (logical number): a number held by another profile is swapped; shortcuts {L}_CLI / {L}_GUI /
        {L}_WSL_CLI follow (renamed before saving, back if the save fails). {} = nothing changed."""
        try:
            logical = int(str(text).strip())
            if logical < 1:
                raise ValueError
        except ValueError:
            raise sp.SystemProfileError("bad_logical", str(text)) from None
        box: dict = {}

        def change(d):
            changes = sp.set_logical(d, pid, logical)
            if changes:
                sp.rename_shortcuts(changes)
                box["changes"] = changes
            return changes

        try:
            changes = self.change(change)
        except OSError:
            if box.get("changes"):
                try:
                    sp.rename_shortcuts({p: (new, old) for p, (old, new) in box["changes"].items()})
                except sp.SystemProfileError:
                    pass
            raise
        if changes is True:
            changes = {}
        if changes:
            self.log("🧩 № " + ", ".join(f"Profile-{p}: {o} -> {n}" for p, (o, n) in changes.items()))
        return changes

    def set_email_manual(self, pid: int, text: str) -> None:
        """Inline edit of the email: typed text is the manual label; empty or the detected email itself goes
        back to the detected one."""
        text = (text or "").strip()

        def change(d):
            detected = sp.get(d, pid).get("email", "")
            sp.set_email_manual(d, pid, "" if text == detected else text)
        self.change(change)

    def set_email(self, pid: int, email: str) -> dict:
        return self.change(lambda d: sp.set_email(d, pid, email) or sp.get(d, pid))

    def set_manual_ip(self, pid: int, text: str) -> None:
        sp.set_manual_ip({"profiles": [{"id": int(pid)}]}, pid, text)       # validate first (bad_ip)
        self.change(lambda d: sp.set_manual_ip(d, pid, text))

    def set_name(self, pid: int, name: str) -> dict:
        return self.change(lambda d: sp.set_name(d, pid, name) or sp.get(d, pid))

    def set_agy(self, pid: int, on: bool) -> dict:
        """Right click -> Добавить / Убрать agy: the agy button on the card (SPEC 18.3)."""
        p = self.change(lambda d: sp.set_agy(d, pid, on) or sp.get(d, pid))
        self.log(f"🧩 Profile-{pid}: agy {'added' if on else 'removed'}")
        return p

    def set_positions(self, ids: list) -> None:
        ids = [int(i) for i in ids]
        self.change(lambda d: sp.set_positions(d, {p: i for i, p in enumerate(ids)}))

    def nodes(self) -> Optional[list]:
        return self.host.node_list() if self.host is not None else None

    def pin(self, pid: int, port: int, nodes: Optional[list] = None) -> dict:
        """First pin of a SystemProxy node, validated with the host's NODE_LIST (I4)."""
        nodes = nodes if nodes is not None else self.nodes()
        if nodes is None:
            raise sp.SystemProfileError("host_down", "NODE_LIST")
        profile = self.change(lambda d: sp.pin(d, pid, int(port), nodes))
        self.log(f"🧩 Profile-{pid} pinned to :{port}")
        return profile

    def check_running(self, pid: int) -> None:
        running = self.running(int(pid))
        if running:
            raise SetRunning(pid, running)

    def unpin(self, pid: int, check: bool = True) -> Optional[int]:
        """Unpin only with the set's processes stopped (7.6); the check is slow (WSL): never on the Tk thread."""
        if check:
            self.check_running(pid)
        old = self.change(lambda d: sp.unpin(d, pid))
        old = None if old is True else old
        self.log(f"🧩 Profile-{pid} unpinned from :{old}")
        return old

    def delete(self, pid: int, check: bool = True, reason: str = "удаление профиля") -> None:
        """Only an unpinned profile with its set stopped; its tails are then cleaned in the background and the
        number stays locked until nothing is left (23)."""
        if check:
            self.check_running(pid)
        self.change(lambda d: sp.delete(d, pid))
        self.log(f"🧩 deleted Profile-{pid}; removing its tails in the background (number {pid} locked)")
        self.tails_check(pid, clean=True, reason=reason)

    def link_node_sids(self, nodes: Optional[list] = None) -> bool:
        """At start: pins made before service names get their node's sid (SPEC 21)."""
        nodes = nodes if nodes is not None else self.nodes()
        if not nodes:
            return False
        data, err = self.read()
        if err or not sp.link_node_sids(json.loads(json.dumps(data)), nodes):
            return False
        try:
            self.change(lambda d: sp.link_node_sids(d, nodes))
        except (sp.SystemProfileError, OSError) as e:
            self.log(f"⚠️ service names: {e}")
            return False
        self.log("🧩 pins linked to the nodes' service names")
        return True

    # ── tails of deleted profiles (profile_tails.py, SPEC 23) ──
    def tails_busy(self) -> set:
        return set(self._tails_busy)

    def tails_check(self, pid: int, clean: bool = True, reason: str = "") -> bool:
        """Off the caller's thread: backup + remove the tails of deleted Profile-N and scan again; the result
        frees the number or keeps it locked. False when a check of pid already runs."""
        pid = int(pid)
        with self._lock:
            if pid in self._tails_busy:
                return False
            self._tails_busy.add(pid)

        def work():
            try:
                res = self.tails_run(pid, clean=clean)
            except Exception as e:                          # a failed check never frees the number
                res = {"state": "stuck", "tails": [{"kind": "error", "path": "profile_tails.run", "side": "windows",
                                                     "note": f"{type(e).__name__}: {e}"}],
                       "failed": [], "backup": "", "checked_at": int(time.time())}
            try:
                profile_tails.log_result(pid, res, reason)
            except OSError:
                pass
            self.tails_done(pid, res)

        self.spawn(work, f"sp-tails-{pid}")
        return True

    def tails_done(self, pid: int, res: dict) -> None:
        with self._lock:
            self._tails_busy.discard(int(pid))
        try:
            self.change(lambda d: sp.tails_result(d, pid, res) or True)
        except (sp.SystemProfileError, OSError) as e:
            self.log(f"⚠️ tails of Profile-{pid}: {e}")
            self.notify()
            return
        if res.get("state") == "clean":
            self.log(f"🧹 Profile-{pid}: no tails left - number {pid} is free again")
        else:
            self.log(f"🧹 Profile-{pid}: {len(res.get('tails') or [])} tail(s) left ({res.get('state')}) - "
                     f"number {pid} stays locked")

    def tails_recheck_all(self, reason: str = "повторная проверка") -> list:
        data, err = self.read()
        ids = [int(r["id"]) for r in (data.get("retired") or [])] if not err else []
        for pid in ids:
            self.tails_check(pid, clean=True, reason=reason)
        return ids

    # ── GET_SYSTEM_PROFILES (today's shape) ──
    def profiles_reply(self, nodes: Optional[list] = None, data: Optional[dict] = None,
                       error: Optional[str] = None) -> dict:
        if data is None:
            data, error = self.read()
        return reply_of(data, nodes, error)

    # ── portable profiles backup (.v2sprof) ──
    def backup_export(self, password: str = "", source_app: Optional[str] = None) -> dict:
        """Export sanitized profiles & tails into a portable .v2sprof payload."""
        import profiles_backup

        data, err = self.read()
        if err:
            raise sp.SystemProfileError("readonly", err)
        return profiles_backup.export_profiles_data(
            data,
            password=str(password or ""),
            source_app=source_app,
        )

    def backup_import(self, data_b64: str, password: str = "", mode: str = "merge",
                      nodes: Optional[list] = None) -> dict:
        """Import a portable .v2sprof backup into this store with pre-import safety copy and node reconciliation."""
        import profiles_backup

        resolved_nodes = nodes if nodes is not None else self.nodes()
        box: dict[str, Any] = {}

        def _apply(existing: dict) -> dict:
            new_store, result = profiles_backup.import_profiles_data(
                existing,
                data_b64,
                password=str(password or ""),
                mode=str(mode or "merge"),
                nodes=resolved_nodes,
            )
            pre_import_path = self.path.with_name(profiles_backup.PRE_IMPORT_FILENAME)
            profiles_backup._atomic_write_json(pre_import_path, existing)
            existing.clear()
            existing.update(new_store)
            result["pre_import_backup"] = str(pre_import_path)
            box["result"] = result
            return result

        self.change(_apply)
        res = box["result"]
        self.log(
            f"📦 profiles backup import ({mode}): imported={res['imported']} "
            f"skipped={res['skipped']} replaced={res['replaced']} unbound={len(res['unbound_proxies'])}"
        )
        return res

    # ── relayed IPC (manifest ipc_commands; gui._ipc_on_command + _ipc_sp_apply before stage 4) ──
    def handle_ipc(self, line: str) -> str:
        raw = (line or "").strip()
        if not raw:
            return "UNKNOWN"
        head, _, tail = raw.partition(" ")
        name = head.upper()
        if name not in IPC_COMMANDS:
            return "UNKNOWN"
        if name in ("SP_BACKUP_EXPORT", "SP_BACKUP_IMPORT"):
            return self._ipc_backup(name, tail.strip())
        args = tail.split() if tail.strip() else []
        try:
            pid = int(args[0]) if name not in ("GET_SYSTEM_PROFILES", "SP_SET_ORDER") else None
            if name == "SP_SET_ORDER":
                order = [int(x) for x in args[0].split(",")]
        except (IndexError, ValueError):
            return _reply(False, error="bad arguments")
        rest = args[1:] if pid is not None else args

        if name == "GET_SYSTEM_PROFILES":
            return json.dumps(self.profiles_reply(self.nodes()), ensure_ascii=False)
        if name in ("SP_CHECK_IP", "SP_CHECK_IP_BRIDGE"):
            return self._ipc_check_ip(pid, name == "SP_CHECK_IP_BRIDGE")
        if name in ("SP_UNPIN", "SP_DELETE"):
            running = self.running(pid)                   # slow (WSL): here, on the connection's own thread
            if running:
                return _reply(False, error="set is running", processes=running)
        data, err = self.read()
        if err:
            return _reply(False, error="read-only: " + err)
        warning = ""
        try:
            if name == "SP_SET_EMAIL":
                self.change(lambda d: sp.set_email(d, pid, rest[0] if rest else ""))
            elif name == "SP_PIN":
                port = int(rest[0])
                nodes = self.nodes()
                if nodes is None:
                    import host_api
                    return _reply(False, error="host_down", detail=f"{host_api.HOST_NAME} не запущен")
                self.change(lambda d: sp.pin(d, pid, port, nodes))
                try:                                         # duplicates of the server (10.11.2026): a warning
                    twins = sp.server_twins(sp.find_node(nodes, port), nodes)
                except sp.SystemProfileError:
                    twins = []
                if twins:
                    warning = "тот же сервер у узлов: " + ", ".join(twins)
                    self.log(f"🧩 Profile-{pid} :{port}: {warning}")
            elif name == "SP_UNPIN":
                self.change(lambda d: sp.unpin(d, pid))
            elif name == "SP_SET_NAME":                      # the user's name; the service name stays (21)
                self.change(lambda d: sp.set_name(d, pid, urllib.parse.unquote(rest[0]) if rest else ""))
            elif name == "SP_SET_ORDER":                     # drag order (22)
                self.change(lambda d: sp.set_positions(d, {p: i for i, p in enumerate(order)}))
            elif name == "SP_DELETE":                        # agent of the "Delete profile" prompt (7.10)
                self.change(lambda d: sp.delete(d, pid))     # refuses a pinned profile: SP_UNPIN first
        except (sp.SystemProfileError, OSError, IndexError, ValueError) as err:
            if getattr(err, "code", "") == "readonly":
                return _reply(False, error="read-only: " + getattr(err, "detail", str(err)))
            return _reply(False, error=getattr(err, "code", "") or str(err), detail=getattr(err, "detail", ""))
        self.log(f"🧩 IPC {name} Profile-{pid}" + (f" :{rest[0]}" if name == "SP_PIN" and rest else ""))
        if name == "SP_DELETE":                              # number locked, tails cleaned in the background
            self.tails_check(pid, clean=True, reason="удаление профиля (промпт)")
            return _reply(True, id=pid, state="cleaning", backup_root=str(profile_tails.BACKUP_ROOT))
        if pid is None:
            return _reply(True)
        data, _ = self.read()
        extra = {"warning": warning} if warning else {}
        try:
            return _reply(True, profile=sp.get(data, pid), **extra)
        except sp.SystemProfileError:
            return _reply(True, **extra)

    def _ipc_check_ip(self, pid: int, bridge: bool) -> str:
        """SP_CHECK_IP(_BRIDGE) <pid> -> NODE_CHECK_IP <pinned port> [bridge] of the host."""
        data, _ = self.read()
        try:
            port = sp.get(data, pid).get("pinned_port")
        except sp.SystemProfileError:
            port = None
        if port is None:
            return _reply(False, error="no pinned node")
        reply = self.host.node_check_ip(int(port), bridge) if self.host is not None else None
        if reply is None:
            import host_api
            return _reply(False, error=f"{host_api.HOST_NAME} не запущен")
        if not reply.get("ok") and reply.get("error") == "no such node":
            return _reply(False, error="no pinned node")
        return json.dumps(reply, ensure_ascii=False)

    def _ipc_backup(self, name: str, payload_text: str) -> str:
        """SP_BACKUP_EXPORT [<json>] / SP_BACKUP_IMPORT <json>."""
        import profiles_backup

        params: dict[str, Any] = {}
        if payload_text:
            try:
                parsed = json.loads(payload_text)
                if not isinstance(parsed, dict):
                    raise ValueError("JSON object expected")
                params = parsed
            except ValueError as e:
                return _reply(False, error="bad_args", detail=f"плохой JSON: {e}")
        try:
            if name == "SP_BACKUP_EXPORT":
                res = self.backup_export(
                    password=str(params.get("password") or ""),
                    source_app=params.get("source_app") or None,
                )
            else:
                res = self.backup_import(
                    data_b64=str(params.get("data_b64") or ""),
                    password=str(params.get("password") or ""),
                    mode=str(params.get("mode") or "merge"),
                )
        except profiles_backup.ProfilesBackupError as e:
            return _reply(False, error=str(e), code=e.code, detail=e.detail)
        except (sp.SystemProfileError, OSError) as e:
            code = getattr(e, "code", "") or "refused"
            return _reply(False, error=str(e), code=code, detail=getattr(e, "detail", ""))
        return json.dumps(res, ensure_ascii=False)
