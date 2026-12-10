"""Overview data models (pure Python, no Tkinter).

Used by gui.py and host_web/overview.py to build structured card/header/topology
representations for the WebUI.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any, Callable, Hashable, Optional

CHECK_BLUE = "#0a84ff"
CHECKED_TAG = "chk_on"

GLOBE = "🌐"
BRIDGE_ICON = "🌉"
EYE_SHUT = "👁"
EYE_OPEN = "🙈"


@dataclass
class Button:
    label: str
    command: Optional[Callable[[], Any]] = None
    bg: str = "#313244"
    fg: str = "#cdd6f4"
    enabled: bool = True
    bold: bool = False
    name: str = ""
    width_labels: tuple[str, ...] = ()
    short: str = ""
    short_width_labels: tuple[str, ...] = ()
    icon: str = ""


@dataclass
class CardModel:
    key: Hashable
    dot: str
    order_text: str
    name: str
    ports: str
    geo: str
    geo_fg: str
    on_order: Optional[Callable[[], Any]] = None
    on_rename: Optional[Callable[[], Any]] = None
    badges: list[tuple[str, str]] = field(default_factory=list)
    badge_edits: dict[int, tuple[str, Callable[[str, bool], bool]]] = field(default_factory=dict)
    buttons: list[Button] = field(default_factory=list)
    checked: Optional[bool] = None
    on_check: Optional[Callable[[bool], Any]] = None
    globe: Optional[str] = None
    on_globe_click: Optional[Callable[[], Any]] = None
    globe_spin: bool = False
    on_geo_click: Optional[Callable[[], Any]] = None
    badge_clicks: dict[int, Callable[[], Any]] = field(default_factory=dict)
    bridge: Optional[str] = None
    bridge_text: str = ""
    on_bridge_click: Optional[Callable[[], Any]] = None


@dataclass
class HeaderModel:
    key: Hashable
    icon: str
    name: str
    count_text: str
    first: bool = False
    on_rename: Optional[Callable[[str, bool], bool]] = None
    select_button: Optional[Button] = None
    actions: list[Button] = field(default_factory=list)
    fixed_order: bool = False
    select_keys: tuple = ()


@dataclass
class TopologyModel:
    """Main-Proxy-Bridge chain above the cards: host_ip -> tunnel -> vless2socks -> Vendor C."""
    stages: list[tuple[str, str, str]]
    button: Optional[Button] = None
    note: str = ""
    key: Hashable = "__topology__"
    eye: Optional[Callable[[], Any]] = None
    eye_open: bool = False


@dataclass
class HintModel:
    text: str
    italic: bool = True
    big: bool = False


_SIG_FIELDS: dict[type, Optional[tuple[str, ...]]] = {}


def _sig(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return tuple(_sig(v) for v in value)
    if isinstance(value, dict):
        return tuple((k, _sig(v)) for k, v in value.items())
    cls = type(value)
    names = _SIG_FIELDS.get(cls, False)
    if names is False:
        names = _SIG_FIELDS[cls] = tuple(f.name for f in fields(value)) if is_dataclass(value) else None
    if names is not None:
        return (cls,) + tuple(_sig(getattr(value, n)) for n in names)
    if callable(value):
        return True
    return value
