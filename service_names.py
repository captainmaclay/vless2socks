"""Service names (служебные названия), SYSTEM_PROFILE_SPEC.md 21.

Every proxy has a service name `Proxy-<n>` (cfg "sid") and every SystemProfile the service name `Profile-<id>`.
A service name is given once and never changes: not by renaming (the shown name is the user's), not by a new
port, link or group. Links between entities are checked by it (a SystemProfile pin records the node's sid).

Proxies: a proxy without a sid gets the next free number; a copy that carried another proxy's sid gets a new
one (the first in list order keeps it). Called when proxies are loaded and before every save.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

PROXY_PREFIX = "Proxy-"
PROFILE_PREFIX = "Profile-"
_SID_RE = re.compile(r"^Proxy-(\d+)$")


def proxy_sid(cfg: dict[str, Any]) -> str:
    return str(cfg.get("sid") or "")


def profile_sid(profile: dict[str, Any]) -> str:
    return f"{PROFILE_PREFIX}{int(profile['id'])}"


def ensure_proxy_sids(cfgs: Iterable[dict[str, Any]]) -> bool:
    """Give every proxy config a unique, permanent sid. Returns True when something was assigned."""
    cfgs = list(cfgs)
    numbers = [int(m.group(1)) for c in cfgs if (m := _SID_RE.match(proxy_sid(c)))]
    nxt = max(numbers, default=0) + 1
    seen: set[str] = set()
    changed = False
    for c in cfgs:
        sid = proxy_sid(c)
        if not _SID_RE.match(sid) or sid in seen:
            c["sid"] = sid = f"{PROXY_PREFIX}{nxt}"
            nxt += 1
            changed = True
        seen.add(sid)
    return changed


def shown_name(name: str, sid: str) -> str:
    """The user's name, or the service name when there is none."""
    return (name or "").strip() or sid
