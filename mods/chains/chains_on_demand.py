"""Nodes the chains mod started on demand, and stopping the ones no chain needs any more (17.11.2026, the user:
"останавливай лишние узлы, запущенные по требованию").

Lean startup (chains_model.lean_reserve) makes the mod start stopped pool members itself when no running bridge
works: Units._start_more (a unit in killswitch) and Watcher._start_on_demand (hop 1 of a plain chain / the
fallback of the main node), chains_model.ON_DEMAND_START per round. Before this module they were never stopped:
17.11.2026 ~500 starts in a day, ~200 xray, 1200 TCP sockets of bridges dialling dead servers, 12k of 16384
dynamic ports taken - every chain fell at once.

- OnDemandBook: every node the mod started on demand (it was STOPPED before - never one the user runs) -> sid, port,
  when started, when last used; kept in memory and in runtime/mods/chains/on_demand.json (atomic: tmp + os.replace),
  so it survives a restart of the mod.
- sweep() (the Watcher, every SWEEP_S): a booked node is stopped (NODE_STOP) when ALL of: no unit / chain / other
  mod / profile uses it (busy_reasons: BridgeClaims, the refs / via of every chain and unit, the front's node, the
  exit node, socket hops, reserves, NODE_LIST flags, apps subgroups, SystemProfiles pinned to its port - when in
  doubt it is busy), it is running and settled, and it has been idle ON_DEMAND_IDLE_S since its start AND since its
  last use. A booked node found stopped (by the user / the host) or gone is dropped from the book (never stopped).
- admit() (before an on-demand start): at most ON_DEMAND_MAX booked nodes that are not used; at the limit the
  oldest idle ones (past GRACE_S) are stopped first, else no more are started.
- CLI (the one-time cleanup of what piled up before this module):
      python -X utf8 mods/chains/chains_on_demand.py --from-log logs/chains.log --dry-run
  the sids of "starting on demand: ..." lines of the log (today by default, --date YYYY-MM-DD / --all-dates) plus
  the book, checked against NODE_LIST (running) and against what the chains use (settings.json "chains",
  runtime/mods/chains/state.json units[].ref / via, apps, NODE_LIST flags); prints what would be stopped; without
  --dry-run stops them with NODE_STOP (the live host, IPC 10199).
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

ON_DEMAND_IDLE_S = 300.0       # booked and unused this long (since its start and its last use) -> stopped
ON_DEMAND_MAX = 12             # booked nodes not used by anyone at once; at the limit the oldest idle ones go first
SWEEP_S = 45.0                 # the Watcher sweeps the book this often
FIRST_SWEEP_S = 60.0           # not before this long after the Watcher started (the units claim their bridges)
GRACE_S = 120.0                # a node just started: NODE_LIST may show it stopped yet - never dropped / evicted
FILE_NAME = "on_demand.json"

# "<date> <time> chain-20: unit-1: no working ... - starting on demand: Proxy-269, Proxy-271; reason=pool_empty"
LOG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) (\S+?): .*?starting on demand: (.+?)(?:; reason=.*)?$")

# NODE_LIST fields that mean someone else uses the node (a truthy value -> never stopped)
NODE_FLAGS = (("chain_bridge", "exit node of a chain"), ("onbridge_chain", "On-Bridge via a chain"),
              ("reserved", "reserved by a chain"), ("on_bridge", "On-Bridge node"),
              ("system_proxy", "system proxy"), ("work_proxy", "work proxy"), ("telegram_proxy", "Telegram proxy"))


def node_port(node: Optional[dict]) -> Optional[int]:
    try:
        if node.get("port") not in (None, ""):
            return int(node["port"])
        return int(str(node.get("listen", "")).rsplit(":", 1)[1])
    except (AttributeError, IndexError, ValueError, TypeError):
        return None


def _walk_refs(obj: Any, add: Callable[[str], Any]) -> None:
    """Every proxy a chain names: "ref" / "node" / "pref" (strings or lists) at any depth (hops, subs, units)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("ref", "node", "pref"):
                for s in (v if isinstance(v, list) else [v]):
                    if isinstance(s, str) and s.strip():
                        add(s.strip())
            elif isinstance(v, (dict, list)):
                _walk_refs(v, add)
    elif isinstance(obj, list):
        for v in obj:
            _walk_refs(v, add)


def _app_sids(apps: Any) -> list:
    out: list = []
    try:
        import chains_model
        subs = chains_model._app_proxy_subs(apps)
    except Exception:
        subs = []
    for sub in subs:
        for s in sub.get("proxies") or []:
            if isinstance(s, str) and s:
                out.append(s)
    return out


def _auto_rotation_sids() -> set:
    """Read-only snapshot of sids currently in auto_rotation.json members/pending (never stops adopted nodes)."""
    out: set = set()
    try:
        import auto_rotation
        if not auto_rotation.is_enabled():
            return out
        loader = getattr(auto_rotation, "load_state", None)
        st = loader() if callable(loader) else auto_rotation.RotationState.load()
        scopes = getattr(st, "scopes", None)
        if scopes is None and isinstance(st, dict):
            scopes = st.get("scopes") or {}
        if isinstance(scopes, dict):
            for sc in scopes.values():
                if not isinstance(sc, dict):
                    continue
                members = sc.get("members") or {}
                if isinstance(members, dict):
                    for sids in members.values():
                        for s in sids or ():
                            if isinstance(s, str) and s.strip():
                                out.add(s.strip())
                elif isinstance(members, (list, set, tuple)):
                    for s in members:
                        if isinstance(s, str) and s.strip():
                            out.add(s.strip())
                pending = sc.get("pending") or {}
                if isinstance(pending, dict):
                    for s in pending:
                        if isinstance(s, str) and s.strip():
                            out.add(s.strip())
    except Exception:
        return set()
    return out


def busy_reasons(nodes: Optional[list], data: Optional[dict] = None, apps: Any = None, state: Optional[dict] = None,
                 watcher: Any = None, profiles: Optional[Callable[[int], list]] = None,
                 rotation: Optional[Iterable[str]] = None) -> dict:
    """{sid: why it must not be stopped} - who uses it now. `state`: {chain id: its state} (state.json / the
    Watcher's chain_state: "via" port, units[].ref / via); `watcher`: the live Watcher (BridgeClaims, via, reserves,
    the fallback of the main node, the units' refs / via / node); `rotation`: sids in Auto-Rotation (None -> read-only
    from auto_rotation.json when Auto-Rotation is enabled). Every source is optional; a broken one is skipped."""
    out: dict = {}
    by_port: dict = {}
    for n in nodes or []:
        p = node_port(n)
        if p:
            by_port[p] = str(n.get("sid") or "")

    def add(sid: Any, why: str) -> None:
        sid = str(sid or "")
        if sid and sid not in out:
            out[sid] = why

    def add_port(port: Any, why: str) -> None:
        try:
            add(by_port.get(int(port)), why)
        except (TypeError, ValueError):
            pass

    for n in nodes or []:
        sid = str(n.get("sid") or "")
        for key, why in NODE_FLAGS:
            if n.get(key):
                add(sid, why)
        p = node_port(n)
        if p and profiles is not None:
            try:
                nums = list(profiles(p) or [])
            except Exception:
                nums = []
            if nums:
                add(sid, "SystemProfile " + ", ".join(map(str, nums)))
    for c in (data or {}).get("chains") or [] if isinstance(data, dict) else []:
        if isinstance(c, dict):
            _walk_refs(c, lambda s, cid=str(c.get("id") or "?"): add(s, f"chain {cid}"))
    for s in _app_sids(apps):
        add(s, "mod Приложения")
    rot_sids = _auto_rotation_sids() if rotation is None else rotation
    for s in rot_sids or ():
        add(s, "Auto-Rotation")
    for cid, st in (state or {}).items() if isinstance(state, dict) else []:
        if not isinstance(st, dict):
            continue
        if st.get("running") is not False and st.get("via"):
            add_port(st.get("via"), f"chain {cid} (via)")
        for u in st.get("units") or []:
            if isinstance(u, dict):
                add(u.get("ref"), f"chain {cid}/{u.get('id') or '?'}")
                if u.get("via"):
                    add_port(u.get("via"), f"chain {cid}/{u.get('id') or '?'} (via)")
        for dkey, dval in (st.get("donor") or {}).items() if isinstance(st.get("donor"), dict) else ():
            if isinstance(dval, dict) and dval.get("sid"):
                add(dval.get("sid"), f"donor of {cid}/{dkey}")
    if watcher is not None:
        try:
            for sid, (cid, uid) in watcher.bridges.snapshot().items():
                add(sid, f"bridge of {cid}/{uid or 'hop 1'}")
        except Exception:
            pass
        try:
            for cid, port in dict(watcher.via).items():
                add_port(port, f"chain {cid} (via)")
        except Exception:
            pass
        try:
            for sid, cid in dict(watcher._reserved).items():
                add(sid, f"reserved by {cid}")
        except Exception:
            pass
        try:
            for cid, sid in dict(watcher._fb_sid).items():
                add(sid, f"fallback of {cid}")
        except Exception:
            pass
        try:
            all_fn = getattr(watcher, "all_donors", None)
            donors_map = all_fn() if callable(all_fn) else dict(getattr(watcher, "_donors", None) or {})
            for cid, ds in (donors_map or {}).items():
                if isinstance(ds, dict):
                    for dkey, dval in dict(ds).items():
                        if isinstance(dval, dict) and dval.get("sid"):
                            add(dval.get("sid"), f"donor of {cid}/{dkey}")
        except Exception:
            pass
        try:
            for cid, run in dict(watcher.units.runs).items():
                if run.node:
                    add(run.node[0], f"node of {cid}")
                for uid, ur in dict(run.units).items():
                    add(ur.ref, f"chain {cid}/{uid}")
                    if ur.via:
                        add_port(ur.via, f"chain {cid}/{uid} (via)")
                _walk_refs(run.chain or {}, lambda s, cid=cid: add(s, f"chain {cid}"))
        except Exception:
            pass
    return out


class OnDemandBook:
    """The nodes the mod started on demand (see the module doc). `path` None - memory only (tests); `wall` - the
    wall clock (the times survive a restart)."""

    def __init__(self, path: Optional[Path] = None, wall: Callable[[], float] = time.time,
                 log: Optional[Callable[[str], Any]] = None, idle_s: float = ON_DEMAND_IDLE_S,
                 max_n: int = ON_DEMAND_MAX, grace_s: float = GRACE_S) -> None:
        self.path = Path(path) if path else None
        self.wall = wall
        self.log = log or (lambda msg: None)
        self.idle_s, self.max_n, self.grace_s = float(idle_s), int(max_n), float(grace_s)
        self._lock = threading.RLock()
        self.entries: dict[str, dict] = {}       # sid -> {"port", "started", "used", "by"}
        self._load()

    # ── the file ──
    def _load(self) -> None:
        if self.path is None:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for sid, e in ((raw or {}).get("nodes") or {}).items() if isinstance(raw, dict) else []:
            try:
                self.entries[str(sid)] = {"port": int(e["port"]), "started": float(e["started"]),
                                          "used": float(e.get("used") or e["started"]), "by": str(e.get("by") or "")}
            except (KeyError, TypeError, ValueError):
                continue

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps({"nodes": self.entries}, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            self.log(f"on-demand book: {e}")

    # ── the book ──
    def sids(self) -> list:
        with self._lock:
            return list(self.entries)

    def note(self, sid: str, port: int, by: str = "") -> None:
        """`sid` (stopped until now) was started on demand by the mod."""
        with self._lock:
            now = self.wall()
            self.entries[str(sid)] = {"port": int(port), "started": now, "used": now, "by": by}
            self._save()

    def forget(self, sid: str) -> None:
        with self._lock:
            if self.entries.pop(str(sid), None) is not None:
                self._save()

    def idle_min(self, sid: str) -> float:
        with self._lock:
            e = self.entries.get(sid)
            return 0.0 if e is None else (self.wall() - max(e["started"], e["used"])) / 60.0

    def _stop(self, sid: str, node: dict, stop: Callable[[int], Any], why: str) -> bool:
        port = node_port(node) or self.entries[sid]["port"]
        idle = self.idle_min(sid)
        try:
            reply = stop(int(port))
        except Exception as e:
            self.log(f"on-demand node {sid} :{port}: NODE_STOP: {type(e).__name__}: {e}")
            return False
        if reply is None or (isinstance(reply, dict) and not reply.get("ok")):
            self.log(f"on-demand node {sid} :{port}: NODE_STOP: {reply}")
            return False
        self.entries.pop(sid, None)
        self.log(f"on-demand node {sid} :{port} stopped: {why}idle {idle:.0f} min, not used by any chain")
        return True

    def _refresh(self, nodes: list, busy: dict) -> dict:
        """Drop the gone / stopped ones (past the grace), mark the used ones; -> {sid: node} of the rest."""
        now = self.wall()
        by_sid = {str(n.get("sid") or ""): n for n in nodes or []}
        out: dict = {}
        changed = False
        for sid, e in list(self.entries.items()):
            node = by_sid.get(sid)
            if node is None:
                del self.entries[sid]               # the proxy is gone
                changed = True
                continue
            if not node.get("running") and not node.get("transitioning"):
                if now - e["started"] >= self.grace_s:
                    del self.entries[sid]           # stopped by the user / the host: never ours to stop again
                    changed = True
                continue
            if sid in busy:
                e["used"] = now
                changed = True
            out[sid] = node
        if changed:
            self._save()
        return out

    def _idle_ones(self, live: dict, busy: dict, min_idle: float) -> list:
        """Booked, running, settled, not used, idle >= min_idle s: the oldest first."""
        now = self.wall()
        rows = []
        for sid, node in live.items():
            e = self.entries.get(sid)
            if e is None or sid in busy or not node.get("running") or node.get("transitioning"):
                continue
            if now - e["started"] < self.grace_s:
                continue
            if now - max(e["started"], e["used"]) >= min_idle:
                rows.append((e["started"], sid))
        return [sid for _t, sid in sorted(rows)]

    def sweep(self, nodes: Optional[list], busy: dict, stop: Callable[[int], Any]) -> list:
        """Stop every booked node idle ON_DEMAND_IDLE_S and used by no one; -> the stopped sids."""
        if nodes is None:
            return []
        with self._lock:
            live = self._refresh(nodes, busy)
            done = [sid for sid in self._idle_ones(live, busy, self.idle_s)
                    if self._stop(sid, live[sid], stop, "")]
            if done:
                self._save()
            return done

    def admit(self, want: list, nodes: Optional[list], busy: dict, stop: Callable[[int], Any], by: str = "") -> list:
        """`want` [(sid, port, ...)] to start on demand -> the ones that may start now (and are booked): only stopped,
        settled nodes (never one running / starting - the user's or anyone's); at most max_n booked nodes not used
        at once: at the limit the oldest idle ones (past the grace) are stopped first."""
        by_sid = {str(n.get("sid") or ""): n for n in nodes or []}
        with self._lock:
            live = self._refresh(nodes or [], busy)
            # the caller saw them stopped; NODE_LIST of now (when it knows them) must agree
            cand = [w for w in want if not (by_sid.get(str(w[0])) or {}).get("running")
                    and not (by_sid.get(str(w[0])) or {}).get("transitioning")]
            if not cand:
                return []
            spare = [s for s in live if s not in busy and s in self.entries]
            need = len(spare) + len(cand) - self.max_n
            if need > 0:
                for sid in self._idle_ones(live, busy, 0.0)[:need]:
                    if self._stop(sid, live[sid], stop, f"limit {self.max_n} reached, "):
                        spare.remove(sid)
            room = max(0, self.max_n - len(spare))
            got = cand[:room]
            if len(got) < len(cand):
                self.log(f"on-demand: limit {self.max_n} of unused started nodes reached - not started: "
                         f"{', '.join(str(w[0]) for w in cand[room:])}")
            now = self.wall()
            for w in got:
                self.entries[str(w[0])] = {"port": int(w[1]), "started": now, "used": now, "by": by}
            if got:
                self._save()
            return got


# ── CLI: the one-time cleanup ──
def log_sids(lines: Iterable[str], date: Optional[str] = None) -> dict:
    """{sid: (first time "YYYY-MM-DD HH:MM:SS", chain id)} of the "starting on demand: ..." lines (of `date` only
    when given)."""
    out: dict = {}
    for line in lines:
        m = LOG_RE.match(line.rstrip("\r\n"))
        if not m or (date and m.group(1) != date):
            continue
        for sid in m.group(4).split(","):
            sid = sid.strip()
            if sid and sid not in out:
                out[sid] = (f"{m.group(1)} {m.group(2)}", m.group(3))
    return out


def plan(cands: dict, nodes: list, busy: dict) -> list:
    """[(sid, port, name, "stop" | "keep: <why>" | "skip: <why>", since)] - sorted: stop first."""
    by_sid = {str(n.get("sid") or ""): n for n in nodes or []}
    rows = []
    for sid, (since, _cid) in sorted(cands.items()):
        n = by_sid.get(sid)
        if n is None:
            rows.append((sid, None, "", "skip: нет в vless2socks", since))
            continue
        port, name = node_port(n), str(n.get("name") or "")
        if not n.get("running"):
            what = "skip: не запущен"
        elif n.get("transitioning"):
            what = "skip: запускается / останавливается"
        elif sid in busy:
            what = f"keep: {busy[sid]}"
        else:
            what = "stop"
        rows.append((sid, port, name, what, since))
    rows.sort(key=lambda r: (r[3] != "stop", r[3], r[0]))
    return rows


def _paths() -> Path:
    mod_dir = Path(__file__).resolve().parent
    app_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else mod_dir.parent.parent
    for p in (str(app_dir), str(mod_dir)):
        if p in sys.path:
            sys.path.remove(p)
        sys.path.insert(0, p)
    return app_dir


def main(argv: Optional[list] = None, host: Any = None, load: Optional[Callable[[], dict]] = None,
         load_apps: Optional[Callable[[], Any]] = None, load_state: Optional[Callable[[], dict]] = None,
         book_path: Optional[Path] = None, profiles: Optional[Callable[[int], list]] = None,
         out: Callable[[str], Any] = print, sleep: Callable[[float], Any] = time.sleep) -> int:
    import argparse
    app_dir = _paths()
    ap = argparse.ArgumentParser(description="Stop the nodes the chains mod started on demand and no chain uses.")
    ap.add_argument("--from-log", type=Path, help="logs/chains.log: its 'starting on demand: ...' lines")
    ap.add_argument("--date", default=time.strftime("%Y-%m-%d"), help="the log lines of this day (default today)")
    ap.add_argument("--all-dates", action="store_true", help="every line of the log")
    ap.add_argument("--no-book", action="store_true", help="not the book runtime/mods/chains/on_demand.json")
    ap.add_argument("--dry-run", action="store_true", help="only print what would be stopped")
    a = ap.parse_args(argv)
    cands: dict = {}
    if a.from_log:
        try:
            with open(a.from_log, encoding="utf-8", errors="replace") as f:
                cands.update(log_sids(f, None if a.all_dates else a.date))
        except OSError as e:
            out(f"log: {e}")
            return 2
    import chains_model
    if not a.no_book:
        if book_path is None:
            try:
                book_path = chains_model.state_path().parent / FILE_NAME
            except Exception:
                book_path = app_dir / "runtime" / "mods" / chains_model.MOD_ID / FILE_NAME
        for sid, e in OnDemandBook(book_path).entries.items():
            cands.setdefault(sid, (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["started"])), e["by"]))
    if host is None:
        from chains_host import HostAPI
        host = HostAPI(timeout=15.0)
    nodes = host.node_list()
    if nodes is None:
        out("vless2socks не ответил на NODE_LIST - ничего не сделано")
        return 3
    if profiles is None:
        import chains_units
        profiles = chains_units.profiles_of_port

    def safe(fn, default):
        try:
            return fn()
        except Exception as e:
            out(f"read: {type(e).__name__}: {e}")
            return default
    data = safe(load or chains_model.load, None)
    if not isinstance(data, dict):
        out("settings.json 'chains' не прочитан - при сомнении ничего не останавливаю")
        return 4
    if load_apps is None:
        def load_apps():
            import apps_model
            return apps_model.load()
    apps = safe(load_apps, None)
    state = safe(load_state or chains_model.load_state, {})
    busy = busy_reasons(nodes, data=data, apps=apps, state=state, profiles=profiles)
    rows = plan(cands, nodes, busy)
    stop = [r for r in rows if r[3] == "stop"]
    out(f"candidates: {len(cands)} (log {'all dates' if a.all_dates else a.date}"
        f"{'' if a.no_book else ' + book'}); running nodes: {sum(1 for n in nodes if n.get('running'))}; "
        f"to stop: {len(stop)}")
    for sid, port, name, what, since in rows:
        out(f"  {what:<6.6s} {sid:<12} :{port or '-':<6} {name[:30]:<30} first on demand {since}"
            + ("" if what == "stop" else f"  [{what}]"))
    if a.dry_run or not stop:
        out("dry run - nothing stopped" if a.dry_run else "nothing to stop")
        return 0
    n = 0
    for sid, port, _name, _what, _since in stop:
        reply = host.node_stop(int(port))
        ok = isinstance(reply, dict) and reply.get("ok")
        n += 1 if ok else 0
        out(f"NODE_STOP {sid} :{port}: {'ok' if ok else reply}")
        sleep(0.2)
    out(f"stopped {n} of {len(stop)}")
    return 0 if n == len(stop) else 1


if __name__ == "__main__":
    sys.exit(main())
