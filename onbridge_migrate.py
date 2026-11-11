"""On-Bridge via chains, stage 2: move the classic On-Bridge nodes onto service chains (SYSTEM_PROFILE_SPEC.md 15.6,
MODS_CONTRACT.md "On-Bridge via chains (stage 2)").

Every node with `"on_bridge": true` in instances.json (and not a bridge itself) gets its own service chain
"On-Bridge · <name>" (`chains_model.make_onbridge_chain`): hop 1 - a bridge auto-picked from the group 🌉 Bridge
(the bridge the user chose, `bridge_pref`, first), hop 2 - the node itself in node mode. The node then rides the
chain through `chain_bridge` (strict: no live bridge - the node waits, never goes direct).

Pure: no tkinter, no gui import. The host (gui.py) calls `plan` / `migrate` with the LIVE cfgs of its nodes and saves
instances.json and settings.json itself (the GUI keeps instances.json in memory - a file written behind its back is
overwritten by its next save). This module only:
- `plan(cfgs, chains_data, nodes)` - what would be moved and what is skipped (with the reason);
- `migrate(cfgs, chains_data, nodes, dry_run=False)` - makes the service chains in `chains_data` and marks the moved
  cfgs (`on_bridge` -> False, `on_bridge_migrated` = date-time; `bridge_pref` / `bridge_strict` stay for a roll back);
- `backup(instances_path, settings_path)` -> backups/onbridge_<YYYYmmdd_HHMMSS>/ copies of both files;
- `rollback(backup_dir, instances_path, settings_path)` - puts the copies back (the current files are copied aside
  first, to backups/onbridge_prerollback_<YYYYmmdd_HHMMSS>/);
- `nodes_from_cfgs(cfgs)` - NODE_LIST-like dicts made from instances.json (CLI and tests; the host passes NODE_LIST).

CLI (reads only; the move itself is done from the GUI / IPC `ONBRIDGE_MIGRATE`):
    python onbridge_migrate.py --plan [--instances P] [--settings P]
    python onbridge_migrate.py --rollback <backup dir> [--instances P] [--settings P] [--force]
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Optional

import apps_model
import chains_model

HERE = Path(__file__).resolve().parent
INSTANCES_FILE = HERE / "instances.json"
SETTINGS_FILE = HERE / "settings.json"
BACKUP_ROOT = HERE / "backups"
LOCK_FILE = HERE / ".vless2socks.lock"
BACKUP_PREFIX = "onbridge_"
PREROLLBACK_PREFIX = "onbridge_prerollback_"

SERVICE = getattr(chains_model, "SERVICE_ONBRIDGE", "on_bridge")
#: protos that run in their own process: they cannot ride the bridge port of a chain (MODS_CONTRACT "Node hop")
OWN_PROCESS = tuple(p for p in getattr(chains_model, "OWN_PROCESS_PROTOS", ("amneziawg", "openvpn"))
                    if p not in getattr(chains_model, "NODE_HOP_PROTOS", ()))     # AmneziaWG rides it (08.11.2026)
#: protos a node hop may have (the node's own xray dials its server through the chain's bridge port)
NODE_PROTOS = ("vless", "wireguard", "socks5", "amneziawg")       # AmneziaWG: its mihomo rides the bridge

WHY_NO_SID = "нет sid (служебного имени) - перезапустите GUI, он его выдаст"
WHY_DUP_SID = "повторный sid"
WHY_HAS_CHAIN = "уже есть служебная цепочка {cid}"
WHY_RIDES = "узел уже едет по цепочке {name}"
WHY_OWN = "{title}: On-Bridge недоступен - свой процесс не умеет ехать по мосту цепочки"
WHY_PROTO = "неизвестный тип ссылки - On-Bridge через цепочку только для VLESS, WireGuard, SOCKS5"
WHY_NO_BRIDGES = "нет мостов: отметьте прокси флагом 🌉 Bridge"
NOTE_PREF_GONE = "выбранный мост :{port} больше не мост - автоподбор"
NOTE_PREF_SELF = "выбранный мост :{port} - сам узел - автоподбор"

_JC_RE = re.compile(r"^\s*(jc|jmin|jmax|s1|s2|h1|h2|h3|h4)\s*=", re.IGNORECASE | re.MULTILINE)


# ── nodes ──
def port_of(cfg: dict) -> Optional[int]:
    """"127.0.0.1:1308" -> 1308; None when there is no port."""
    _host, _sep, port = str((cfg or {}).get("listen") or "").rpartition(":")
    try:
        value = int(port)
    except ValueError:
        return None
    return value if 0 < value < 65536 else None


def proto_of(cfg: dict) -> str:
    """Proto of the node's link as NODE_LIST has it (`apps_model.proto_of_url`); a raw WireGuard .conf -> wireguard,
    with AmneziaWG fields (Jc, S1, H1, ...) -> amneziawg; "" - unknown."""
    url = str((cfg or {}).get("url") or "")
    proto = apps_model.proto_of_url(url)
    if proto:
        return proto
    if "[interface]" in url.lower():
        return "amneziawg" if _JC_RE.search(url) else "wireguard"
    return ""


def name_of(cfg: dict) -> str:
    name = str((cfg or {}).get("name") or "").strip()
    if name:
        return name
    port = port_of(cfg)
    if port == 1015:
        return "System Proxy"
    return str((cfg or {}).get("sid") or "") or (f"Proxy :{port}" if port else "Proxy")


def _order(cfg: dict, index: int) -> float:
    """Overview order as gui.ProxyInstance.get_order: "order", 0 for 1015, else the place in instances.json."""
    try:
        return max(0.0, float(cfg["order"]))
    except (KeyError, TypeError, ValueError):
        return 0.0 if port_of(cfg) == 1015 else float(index)


def nodes_from_cfgs(cfgs: Iterable[dict]) -> list[dict]:
    """NODE_LIST-like dicts from instances.json cfgs, in the Overview order (order, then the place in the file):
    {"sid", "name", "port", "proto", "running", "bridge", "on_bridge", "chain_bridge"}. "running" is False - the
    file does not know it (the host passes its live NODE_LIST instead)."""
    items = [(i, c) for i, c in enumerate(cfgs or []) if isinstance(c, dict)]
    items.sort(key=lambda ic: (_order(ic[1], ic[0]), ic[0]))
    out = []
    for _i, cfg in items:
        cb = cfg.get("chain_bridge")
        out.append({"sid": str(cfg.get("sid") or ""), "name": name_of(cfg), "port": port_of(cfg),
                    "proto": proto_of(cfg), "running": False, "bridge": bool(cfg.get("bridge", False)),
                    "on_bridge": bool(cfg.get("on_bridge", False)),
                    "chain_bridge": dict(cb) if isinstance(cb, dict) and cb.get("chain") else None})
    return out


def _node(nodes, sid: str) -> Optional[dict]:
    return next((n for n in nodes or () if isinstance(n, dict) and n.get("sid") == sid), None)


def _node_by_port(nodes, port: int) -> Optional[dict]:
    for n in nodes or ():
        try:
            if isinstance(n, dict) and int(n.get("port") or 0) == port:
                return n
        except (TypeError, ValueError):
            continue
    return None


def bridge_sids(nodes, own: str = "") -> list[str]:
    """Sids of the bridges (NODE_LIST "bridge": true) in NODE_LIST order, without `own`."""
    return [n["sid"] for n in nodes or () if isinstance(n, dict) and n.get("bridge") and n.get("sid")
            and n["sid"] != own]


# ── chains ──
def _chains(chains_data: dict) -> list[dict]:
    items = (chains_data or {}).get("chains")
    return [c for c in items if isinstance(c, dict)] if isinstance(items, list) else []


def service_chain(chains_data: dict, sid: str) -> Optional[dict]:
    """The service On-Bridge chain of node `sid` (field "service" == on_bridge, "node" == sid), None - none."""
    if hasattr(chains_model, "onbridge_chain"):
        return chains_model.onbridge_chain({"chains": _chains(chains_data)}, sid)
    return next((c for c in _chains(chains_data) if c.get("service") == SERVICE and c.get("node") == sid), None)


def _chain_name(chains_data: dict, cid: str) -> str:
    c = next((c for c in _chains(chains_data) if c.get("id") == cid), None)
    return str(c.get("name") or cid) if c else cid


def _pref_bridge(cfg: dict, nodes, own: str) -> tuple[str, str]:
    """bridge_pref (the PORT of the bridge) -> (sid of that bridge or "", note)."""
    raw = cfg.get("bridge_pref")
    if raw in (None, ""):
        return "", ""
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return "", ""
    node = _node_by_port(nodes, port)
    if node is None or not node.get("bridge") or not node.get("sid"):
        return "", NOTE_PREF_GONE.format(port=port)
    if node["sid"] == own:
        return "", NOTE_PREF_SELF.format(port=port)
    return node["sid"], ""


# ── plan / migrate ──
def plan(cfgs: list[dict], chains_data: dict, nodes: list[dict]) -> list[dict]:
    """One row per node with `"on_bridge": true` that is not a bridge itself, in the order of `cfgs`:
    {"sid", "name", "port", "proto", "pref": sid | "", "pref_port": int | None, "strict": bool,
     "action": "chain" | "skip", "why": "" | reason, "note": "" | remark}.
    Skipped: no sid, a repeated sid, AmneziaWG / OpenVPN (own process), an unknown link, a node that already has its
    service chain or rides another chain (chain_bridge), no bridges at all."""
    rows: list[dict] = []
    seen: set[str] = set()
    for cfg in cfgs or []:
        if not isinstance(cfg, dict) or not cfg.get("on_bridge") or cfg.get("bridge"):
            continue
        sid = str(cfg.get("sid") or "").strip()
        node = _node(nodes, sid) if sid else None
        proto = str((node or {}).get("proto") or "") or proto_of(cfg)
        pref, note = _pref_bridge(cfg, nodes, sid)
        try:
            pref_port = int(cfg["bridge_pref"]) if cfg.get("bridge_pref") not in (None, "") else None
        except (TypeError, ValueError):
            pref_port = None
        row = {"sid": sid, "name": str((node or {}).get("name") or "") or name_of(cfg), "port": port_of(cfg),
               "proto": proto, "pref": pref, "pref_port": pref_port,
               "strict": bool(cfg.get("bridge_strict", False)) and pref_port is not None,
               "action": "chain", "why": "", "note": note}
        cb = cfg.get("chain_bridge") if isinstance(cfg.get("chain_bridge"), dict) else None
        have = service_chain(chains_data, sid) if sid else None
        if not sid:
            why = WHY_NO_SID
        elif sid in seen:
            why = WHY_DUP_SID
        elif have is not None:
            why = WHY_HAS_CHAIN.format(cid=have.get("id", ""))
        elif cb and cb.get("chain"):
            why = WHY_RIDES.format(name=_chain_name(chains_data, str(cb["chain"])))
        elif proto in OWN_PROCESS:
            why = WHY_OWN.format(title=chains_model.proto_title(proto))
        elif proto not in NODE_PROTOS:
            why = WHY_PROTO
        elif not bridge_sids(nodes, own=sid):
            why = WHY_NO_BRIDGES
        else:
            why = ""
        if sid:
            seen.add(sid)
        if why:
            row["action"], row["why"] = "skip", why
        rows.append(row)
    return rows


def now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def migrate(cfgs: list[dict], chains_data: dict, nodes: list[dict], dry_run: bool = False) -> list[dict]:
    """Run `plan`: for every "chain" row `chains_model.make_onbridge_chain(chains_data, sid, nodes, pref)` (in place),
    the cfg gets `on_bridge` False and `on_bridge_migrated` = date-time; `bridge_pref` / `bridge_strict` stay (roll
    back). Returns the plan rows with "result": "done" / "skip" / "error: <reason>" (dry_run: "dry-run" instead of
    "done", nothing changed), plus "chain" (id) and "bridge" (sid of hop 1) for the done ones.
    The caller saves instances.json (the GUI's own save) and chains_data (`chains_model.save`) and sends REFRESH."""
    rows = plan(cfgs, chains_data, nodes)
    by_sid = {}
    for cfg in cfgs or []:
        if isinstance(cfg, dict) and cfg.get("sid") and cfg.get("on_bridge") and not cfg.get("bridge"):
            by_sid.setdefault(str(cfg["sid"]).strip(), cfg)
    stamp = now_text()
    for row in rows:
        row["chain"], row["bridge"] = "", ""
        if row["action"] != "chain":
            row["result"] = "skip"
            continue
        if dry_run:
            row["result"] = "dry-run"
            continue
        try:
            chain = chains_model.make_onbridge_chain(chains_data, row["sid"], nodes=nodes, pref=row["pref"])
        except Exception as exc:          # ValueError with the reason; anything else - the same, never half done
            row["result"] = f"error: {exc}"
            continue
        cfg = by_sid.get(row["sid"])
        if cfg is not None:
            cfg["on_bridge"] = False
            cfg["on_bridge_migrated"] = stamp
        hops = (chain or {}).get("hops") or []
        row["chain"] = str((chain or {}).get("id") or "")
        row["bridge"] = str(hops[0].get("ref") or "") if hops and isinstance(hops[0], dict) else ""
        row["result"] = "done"
    return rows


# ── backup / rollback ──
def _stamp_dir(root: Path, prefix: str) -> Path:
    base = root / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}"
    path, n = base, 1
    while path.exists():
        n += 1
        path = base.with_name(f"{base.name}_{n}")
    return path


def _copy_pair(dst: Path, instances_path: Path, settings_path: Path) -> Path:
    dst.mkdir(parents=True, exist_ok=False)
    for src, name in ((instances_path, "instances.json"), (settings_path, "settings.json")):
        if src.is_file():
            shutil.copy2(src, dst / name)
    return dst


def backup(instances_path, settings_path, root=None) -> Path:
    """Copies of instances.json and settings.json to <root>/onbridge_<YYYYmmdd_HHMMSS>/ (root: backups/ next to
    this module; _2, _3 ... when the second is taken). A missing file is not copied; neither exists - error."""
    ip, sp = Path(instances_path), Path(settings_path)
    if not ip.is_file() and not sp.is_file():
        raise FileNotFoundError(f"нечего сохранять: нет {ip} и {sp}")
    return _copy_pair(_stamp_dir(Path(root) if root else BACKUP_ROOT, BACKUP_PREFIX), ip, sp)


def _put_back(src: Path, dst: Path) -> None:
    tmp = dst.with_name(dst.name + ".onbridge.tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def rollback(backup_dir, instances_path, settings_path) -> None:
    """Put the copies of `backup_dir` back over instances_path / settings_path (each file that is in the backup;
    atomic replace). The current files are copied aside first to onbridge_prerollback_<time>/ next to backup_dir.
    The GUI must be closed (it keeps instances.json in memory and would write it again)."""
    bdir = Path(backup_dir)
    src_i, src_s = bdir / "instances.json", bdir / "settings.json"
    if not src_i.is_file() and not src_s.is_file():
        raise FileNotFoundError(f"в {bdir} нет instances.json и settings.json")
    for src in (src_i, src_s):
        if src.is_file():
            json.loads(src.read_text(encoding="utf-8"))          # a broken copy is never put back
    ip, sp = Path(instances_path), Path(settings_path)
    if ip.is_file() or sp.is_file():
        _copy_pair(_stamp_dir(bdir.parent, PREROLLBACK_PREFIX), ip, sp)
    if src_i.is_file():
        _put_back(src_i, ip)
    if src_s.is_file():
        _put_back(src_s, sp)


def gui_running(lock_path=None) -> bool:
    """True when the GUI holds its single-instance lock (.vless2socks.lock)."""
    path = Path(lock_path) if lock_path else LOCK_FILE
    if not path.exists():
        return False
    try:
        if sys.platform == "win32":
            import msvcrt
            with open(path, "a+b") as f:
                f.seek(0)
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    return True
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                return False
        import fcntl
        with open(path, "a+b") as f:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            return False
    except OSError:
        return False


# ── CLI ──
def _read_json(path: Path, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def format_plan(rows: list[dict], nodes: list[dict], preview: Optional[list[dict]] = None) -> str:
    """Plan as text (no links, no keys): one line per node, the bridges of the group 🌉 Bridge at the end."""
    def bridge_text(sid: str) -> str:
        n = _node(nodes, sid)
        return f"{sid} :{n.get('port')} {n.get('name', '')}" if n else sid

    done = {r["sid"]: r for r in preview or [] if r.get("sid")}
    lines = [f"On-Bridge -> служебные цепочки: узлов On-Bridge {len(rows)}, "
             f"перенос {sum(1 for r in rows if r['action'] == 'chain')}, "
             f"пропуск {sum(1 for r in rows if r['action'] == 'skip')}"]
    for r in rows:
        title = chains_model.proto_title(r["proto"]) if r["proto"] else "?"
        head = f"- {r['sid'] or '(нет sid)'} :{r['port']} {r['name']} [{title}]"
        if r["action"] == "chain":
            pref = bridge_text(r["pref"]) if r["pref"] else "нет (автоподбор)"
            text = f"{head}: цепочка \"On-Bridge · {r['name']}\", мост первым: {pref}"
            if r.get("strict"):
                text += "; было \"только этот мост\" - в цепочке строго всегда (без прямого)"
            p = done.get(r["sid"])
            if p and p.get("result") == "done" and p.get("bridge"):
                text += f"; звено 1 сейчас: {bridge_text(p['bridge'])}"
            elif p and str(p.get("result", "")).startswith("error"):
                text += f"; {p['result']}"
        else:
            text = f"{head}: пропуск - {r['why']}"
        if r.get("note"):
            text += f" ({r['note']})"
        lines.append(text)
    bridges = bridge_sids(nodes)
    lines.append(f"Мосты группы 🌉 Bridge ({len(bridges)}), порядок пула (pref узла - первым):")
    lines.extend(f"  {i}. {bridge_text(sid)}" for i, sid in enumerate(bridges, 1))
    return "\n".join(lines)


def cli_plan(instances_path: Path, settings_path: Path) -> str:
    """Read both files (only read), make the plan and, when chains_model can already make service chains, a trial
    run on copies (shows hop 1 each chain would get). Nothing is written."""
    cfgs = _read_json(instances_path, [])
    if isinstance(cfgs, dict):
        cfgs = cfgs.get("instances", [])
    settings = _read_json(settings_path, {})
    chains_data = settings.get(chains_model.SETTINGS_KEY) if isinstance(settings, dict) else None
    if not isinstance(chains_data, dict):
        chains_data = chains_model.empty()
    nodes = nodes_from_cfgs(cfgs)
    rows = plan(cfgs, chains_data, nodes)
    preview = None
    if hasattr(chains_model, "make_onbridge_chain"):
        preview = migrate(copy.deepcopy(cfgs), copy.deepcopy(chains_data), nodes)
    return format_plan(rows, nodes, preview)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="On-Bridge -> служебные цепочки (план и откат; перенос - из GUI)")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--plan", action="store_true", help="напечатать план (файлы только читаются)")
    group.add_argument("--rollback", metavar="DIR", help="вернуть instances.json и settings.json из бэкапа")
    ap.add_argument("--instances", default=str(INSTANCES_FILE))
    ap.add_argument("--settings", default=str(SETTINGS_FILE))
    ap.add_argument("--force", action="store_true", help="откат даже при запущенном GUI")
    args = ap.parse_args(argv)
    if args.plan:
        print(cli_plan(Path(args.instances), Path(args.settings)))
        return 0
    if gui_running() and not args.force:
        print("GUI vless2socks запущен: закройте его перед откатом (он держит instances.json в памяти "
              "и перезапишет файл). --force - откатить всё равно.", file=sys.stderr)
        return 2
    rollback(args.rollback, args.instances, args.settings)
    print(f"Откат из {args.rollback}: instances.json и settings.json восстановлены. Запустите GUI.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
