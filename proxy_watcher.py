"""Watcher: the one place that decides which proxies are kept up.

It replaces the separate Zapret2 Watcher and the per-proxy "auto reconnect" switch:

* What is watched is a selection of targets: ``all``, the flags TelegramProxy and
  SystemProxy, and proxy groups. Picking a flag or a group drops ``all``; picking
  ``all`` drops the rest; an empty selection falls back to ``all``.
* SystemProxy, WorkProxy and Bridge proxies are always watched, whatever the selection: they
  carry the system-wide and the work traffic and the On-Bridge proxies, so a selection of a few groups must not
  leave them down after a restart.
* At program start only watched proxies are started (when the Watcher is on).
* While the Watcher is on, a watched proxy that is down (and was not stopped by the
  user) is brought back up, with pauses between attempts from the reconnect intervals.
* Stop-list and back-off pause (node_backoff.py, runtime/watcher_backoff.json): such a node is not watched at all
  (not started, not revived) - a node that does not come up pauses for 10 min -> 30 min -> 2 h -> 6 h.
* Status pills: TelegramProxy, SystemProxy, WorkProxy, Bridge and every selected group, as running/total.
* Auto-Rotation (auto_rotation.py, setting ``auto_rotation_enabled``): the selection is set aside and, inside
  the scope, only the rotation set (N VLESS + M AmneziaWG, members and pending candidates) is watched; the
  always-watched flags above and the nodes the chains kept up need (bridges, hops, exits) stay watched. The
  pills then show one "Auto-Rotation" pill instead of All / groups.
  The rotation and the selection are exclusive in the menu (shown_checked, pick_while_rotating): the selection is
  kept while the rotation is on and comes back when it is switched off.

This module has no Tk code; the GUI drives it (see VlessApp).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

import auto_rotation
import node_backoff
import proxy_groups
import settings_manager

ALL = "all"
FLAG_TELEGRAM = "flag:telegram"
FLAG_SYSTEM = "flag:system"
FLAG_WORK = "flag:work"
FLAG_BRIDGE = "flag:bridge"
FLAGS = (FLAG_TELEGRAM, FLAG_SYSTEM, FLAG_WORK)
GROUP_PREFIX = "group:"

ENABLED_KEY = "watcher_enabled"
TARGETS_KEY = "watcher_targets"

PROXY_SCHEMES = ("vless://", "socks5://", "socks://", "wireguard://", "wg://", "amneziawg://", "awg://")


def group_key(group_id: str) -> str:
    return GROUP_PREFIX + str(group_id)


def group_id_of(key: str) -> Optional[str]:
    return key[len(GROUP_PREFIX):] if key.startswith(GROUP_PREFIX) else None


WORKSPACE_PREFIX = "workspace:"


def workspace_key(ws_id: str) -> str:
    """Watcher target: every proxy of WorkSpace{N} (its groups and the proxies sent to it, 17)."""
    return WORKSPACE_PREFIX + str(ws_id)


def workspace_id_of(key: str) -> Optional[str]:
    return key[len(WORKSPACE_PREFIX):] if key.startswith(WORKSPACE_PREFIX) else None


#: The WorkSpace shown in the GUI (header selector) is also the Watcher scope - one setting (17)
SCOPE_KEY = "workspace_current"
_UNSET = object()


def get_scope() -> str:
    """Watcher scope (17): "" = all proxies, else the id of a WorkSpace whose proxies alone are watched
    (narrowed further by the selected groups). An unknown WorkSpace falls back to all."""
    ws_id = str(settings_manager.get_setting(SCOPE_KEY, "") or "")
    return ws_id if ws_id and ws_id in _known_workspaces() else ""


def set_scope(ws_id: str) -> str:
    ws_id = str(ws_id or "")
    if ws_id and ws_id not in _known_workspaces():
        ws_id = ""
    settings_manager.set_setting(SCOPE_KEY, ws_id)
    return ws_id


def scope_ws():
    """The WorkSpace dict of the current scope, None for all proxies."""
    ws_id = get_scope()
    if not ws_id:
        return None
    import workspaces
    return workspaces.get(ws_id)


_known_ws_cache: tuple = (None, -1, frozenset(), None)


def _known_workspaces() -> set:
    """Ids of the WorkSpaces. 19.11.2026 (CPU): remembered per stamp of settings.json (and this process' saves) -
    get_scope runs per card of the Overview, and get_setting deep-copied all the WorkSpaces each time."""
    global _known_ws_cache
    stamp = settings_manager.file_stamp()
    gen = getattr(settings_manager, "_save_gen", None)
    getter = settings_manager.get_setting                 # a patched getter (tests) is never answered from the memo
    if (stamp is not None and gen is not None and _known_ws_cache[0] == stamp and _known_ws_cache[1] == gen
            and _known_ws_cache[3] is getter):
        return set(_known_ws_cache[2])
    raw = getter("workspaces", []) or []
    out = {str(w.get("id")) for w in raw if isinstance(w, dict) and w.get("id")}
    if stamp is not None and gen is not None:
        _known_ws_cache = (stamp, gen, frozenset(out), getter)
    return out


# ── settings ──
def is_enabled() -> bool:
    value = settings_manager.get_setting(ENABLED_KEY, None)
    if value is None:
        # first run after the update: on if the old autostart or auto-reconnect was on,
        # so nothing changes until the user narrows the selection
        return bool(settings_manager.get_setting("autostart_proxies", True)
                    or settings_manager.get_setting("auto_reconnect", True))
    return bool(value)


def set_enabled(enabled: bool) -> None:
    settings_manager.set_setting(ENABLED_KEY, bool(enabled))


def get_targets(known_group_ids: Optional[Iterable[str]] = None) -> list[str]:
    raw = settings_manager.get_setting(TARGETS_KEY, None)
    return normalize(raw if isinstance(raw, list) else [ALL], known_group_ids)


def set_targets(targets: Sequence[str], known_group_ids: Optional[Iterable[str]] = None) -> list[str]:
    clean = normalize(targets, known_group_ids)
    settings_manager.set_setting(TARGETS_KEY, clean)
    return clean


def normalize(targets: Iterable[str], known_group_ids: Optional[Iterable[str]] = None) -> list[str]:
    """Keep known keys in a stable order; ``all`` excludes everything else; empty -> all."""
    known = None if known_group_ids is None else {str(g) for g in known_group_ids}
    out: list[str] = []
    for key in targets or ():
        key = str(key)
        if key == ALL:
            return [ALL]
        if key in FLAGS or (key.startswith(GROUP_PREFIX) and (known is None or group_id_of(key) in known))                 or (key.startswith(WORKSPACE_PREFIX) and workspace_id_of(key) in _known_workspaces()):
            if key not in out:
                out.append(key)
    return out or [ALL]


def toggle(targets: Sequence[str], key: str, known_group_ids: Optional[Iterable[str]] = None) -> list[str]:
    """Menu click on `key`. ``all`` selects only itself; anything else drops ``all``."""
    if key == ALL:
        return [ALL]
    current = [k for k in normalize(targets, known_group_ids) if k != ALL]
    if key in current:
        current.remove(key)
    else:
        current.append(key)
    return normalize(current, known_group_ids)


def pick_while_rotating(targets: Sequence[str], key: str,
                        known_group_ids: Optional[Iterable[str]] = None) -> list[str]:
    """A target row clicked while Auto-Rotation is on (the rows are greyed, the rotation is switched off by the
    click): the saved selection comes back with `key` checked - kept as it is when `key` is in it already,
    otherwise `key` is toggled in (``all`` alone for ``all``)."""
    saved = normalize(targets, known_group_ids)
    if str(key) in saved:
        return saved
    return toggle(saved, key, known_group_ids)


def shown_checked(targets: Sequence[str], key: str, rotation_on: bool) -> bool:
    """The check mark of a target row in the Watcher menu: Auto-Rotation and the selection (All / groups) are
    exclusive - while the rotation is on no target row is checked (the selection is kept for later)."""
    return (not rotation_on) and key in targets


# ── membership ──
def has_url(cfg: dict[str, Any]) -> bool:
    return str(cfg.get("url", "")).strip().startswith(PROXY_SCHEMES)


def _is_work(inst: Any) -> bool:
    check = getattr(inst, "is_work_proxy", None)
    return bool(check()) if callable(check) else False


def _is_bridge(inst: Any) -> bool:
    check = getattr(inst, "is_bridge_node", None)
    return bool(check()) if callable(check) else False


def _is_telegram(inst: Any) -> bool:
    check = getattr(inst, "is_telegram_proxy", None)
    return bool(check()) if callable(check) else False


def always_watched(inst: Any) -> bool:
    """SystemProxy, WorkProxy, Bridge and TelegramProxy are kept up whatever the selection: On-Bridge
    proxies (Vendor C sets among them) ride the bridges (SYSTEM_PROFILE_SPEC.md 15), and Telegram
    must not stay down after a start with a narrow selection (02.11.2026).
    19.11.2026: "always watched" no longer means "never paused" for Bridge / TelegramProxy - a dead one goes on the
    node_backoff pause like any node (9 dead bridges were restarted in a loop, "try 29 without a stable run"), only the
    last bridge / Telegram node still tried stays exempt (node_backoff._exempt); SystemProxy / WorkProxy are never
    paused automatically. A paused node is not watched (is_watched checks node_backoff.blocked first)."""
    return bool(inst.is_system_proxy()) or _is_work(inst) or _is_bridge(inst) or _is_telegram(inst)


def is_watched(inst: Any, targets: Sequence[str], ws: Any = _UNSET, chain_sids: Optional[set] = None) -> bool:
    """Always-watched flags first; then the scope (a WorkSpace or all); inside it ``all`` or the selected
    flags / groups. Pass `ws` (scope_ws()) when checking many proxies - it reads the settings once; the same for
    `chain_sids` (auto_rotation.chain_nodes of all proxies), used only while Auto-Rotation is on.
    A node on the stop-list or on a back-off pause (node_backoff) is never watched, whatever else applies."""
    if node_backoff.blocked(inst):
        return False
    if always_watched(inst):
        return True
    if ws is _UNSET:
        ws = scope_ws()
    if ws is not None:
        import workspaces
        if not workspaces.contains(ws, inst.cfg):
            return False
    if auto_rotation.is_enabled():
        # Auto-Rotation: only the rotation set of the scope (members and candidates being verified) and the nodes
        # the chains kept up need (bridges / hops / exits, 12.11.2026 - else the chains sit in killswitch)
        if auto_rotation.is_chain_node(inst, chain_sids):
            return True
        return auto_rotation.is_member(inst, ws["id"] if ws is not None else "", include_pending=True)
    if ALL in targets:
        return True
    if FLAG_TELEGRAM in targets and inst.is_telegram_proxy():
        return True
    groups = {group_key(g) for g in proxy_groups.group_ids_of(inst.cfg)}
    if any(k in groups for k in targets):
        return True
    ws_ids = {workspace_id_of(k) for k in targets if k.startswith(WORKSPACE_PREFIX)}
    if ws_ids:
        import workspaces
        return any(workspaces.contains(ws, inst.cfg) for ws in workspaces.load() if ws["id"] in ws_ids)
    return False


def _chain_sids(instances: Sequence[Any]) -> Optional[set]:
    """auto_rotation.chain_nodes once for a loop over many proxies (None while Auto-Rotation is off: not used)."""
    return auto_rotation.chain_nodes(instances) if auto_rotation.is_enabled() else None


def watched(instances: Iterable[Any], targets: Sequence[str]) -> list[Any]:
    ws = scope_ws()
    instances = list(instances)
    chain_sids = _chain_sids(instances)
    return [i for i in instances if is_watched(i, targets, ws, chain_sids)]


def startup_set(instances: Iterable[Any], targets: Sequence[str]) -> list[Any]:
    """Proxies to start when the program starts: watched ones with a usable URL."""
    return [i for i in watched(instances, targets) if has_url(i.cfg) and not i.running]


# ── status pills ──
@dataclass(frozen=True)
class Pill:
    key: str
    label: str
    up: int
    total: int

    @property
    def state(self) -> str:
        if not self.total:
            return "none"
        if self.up == self.total:
            return "ok"
        return "partial" if self.up else "down"


def _count(instances: Sequence[Any], belongs) -> tuple[int, int]:
    members = [i for i in instances if belongs(i) and has_url(i.cfg)]
    return sum(1 for i in members if i.running), len(members)


def pills(instances: Sequence[Any], targets: Sequence[str], groups: Sequence[dict]) -> list[Pill]:
    """TelegramProxy, SystemProxy, WorkProxy and Bridge always; then ``All`` or every selected group."""
    out = [Pill(FLAG_TELEGRAM, "TelegramProxy", *_count(instances, lambda i: i.is_telegram_proxy())),
           Pill(FLAG_SYSTEM, "SystemProxy", *_count(instances, lambda i: i.is_system_proxy())),
           Pill(FLAG_WORK, "WorkProxy", *_count(instances, _is_work)),
           Pill(FLAG_BRIDGE, "Bridge", *_count(instances, _is_bridge))]
    scope = scope_ws()
    if auto_rotation.is_enabled():
        up, total = auto_rotation.counts(instances, scope["id"] if scope is not None else "")
        out.append(Pill(auto_rotation.PILL_KEY, "Auto-Rotation", up, total))
        return out
    if scope is not None:
        import workspaces
        instances = [i for i in instances if workspaces.contains(scope, i.cfg)]
    if ALL in targets:
        out.append(Pill(ALL, scope["name"] if scope is not None else "All", *_count(instances, lambda i: True)))
        return out
    names = {str(g["id"]): g.get("name", "") for g in groups}
    ws_by_id = {}
    if any(k.startswith(WORKSPACE_PREFIX) for k in targets):
        import workspaces
        ws_by_id = {w["id"]: w for w in workspaces.load()}
    for key in targets:
        ws = ws_by_id.get(workspace_id_of(key) or "")
        if ws is not None:
            out.append(Pill(key, ws["name"], *_count(instances, lambda i, w=ws: workspaces.contains(w, i.cfg))))
            continue
        gid = group_id_of(key)
        if gid is not None and gid in names:
            out.append(Pill(key, names[gid], *_count(
                instances, lambda i, g=gid: g in proxy_groups.group_ids_of(i.cfg))))
    return out


# ── keeping proxies up ──
class Reviver:
    """Decides which watched proxies to bring back up, with per-proxy pauses between
    attempts (the reconnect intervals: 10, 15, 30, 60 ... seconds)."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._next_try: dict[int, float] = {}
        self._attempts: dict[int, int] = {}

    @staticmethod
    def _intervals() -> list[int]:
        raw = settings_manager.get_setting("reconnect_intervals", settings_manager.DEFAULT_RECONNECT_INTERVALS)
        return settings_manager.parse_reconnect_intervals(raw) or [10, 15, 30, 60, 120, 180, 30]

    def needs_reviving(self, inst: Any) -> bool:
        return (has_url(inst.cfg) and not inst.running and not inst.is_transitioning
                and not getattr(inst, "_manual_stop", False))

    def due(self, instances: Iterable[Any], targets: Sequence[str], enabled: bool) -> list[Any]:
        """Watched proxies that are down and whose pause is over; schedules the next pause."""
        now = self._clock()
        ws = scope_ws()
        instances = list(instances)
        chain_sids = _chain_sids(instances) if enabled else None
        out = []
        for inst in instances:
            key = id(inst)
            if inst.running:
                self._next_try.pop(key, None)       # up again: the next failure starts from the
                self._attempts.pop(key, None)       # shortest pause
                continue
            if not enabled or not is_watched(inst, targets, ws, chain_sids) or not self.needs_reviving(inst):
                continue
            if key not in self._next_try:
                self._next_try[key] = now + self._intervals()[0]   # first sight of it down: wait one pause
                self._attempts[key] = 0
                continue
            if now < self._next_try[key]:
                continue
            n = self._attempts.get(key, 0)
            intervals = self._intervals()
            self._attempts[key] = n + 1
            self._next_try[key] = now + intervals[min(n + 1, len(intervals) - 1)]
            out.append(inst)
        return out

    def attempts(self, inst: Any) -> int:
        return self._attempts.get(id(inst), 0)

    def forget(self, inst: Any) -> None:
        self._next_try.pop(id(inst), None)
        self._attempts.pop(id(inst), None)
