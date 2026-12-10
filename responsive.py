"""Responsive layout presets and label helpers (pure Python, no Tkinter)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

MINI, SNAP, COMPACT, STANDARD, WIDE = "mini", "snap", "compact", "standard", "wide"


@dataclass(frozen=True)
class Layout:
    key: str
    title_key: str
    preset: tuple[int, int]
    aspect: str


LAYOUTS: tuple[Layout, ...] = (
    Layout(MINI, "layout_mini", (560, 920), "3:5"),
    Layout(SNAP, "layout_snap", (768, 920), "5:6"),
    Layout(COMPACT, "layout_compact", (900, 680), "4:3"),
    Layout(STANDARD, "layout_standard", (1280, 800), "16:10"),
    Layout(WIDE, "layout_wide", (1536, 864), "16:9"),
)
BY_KEY = {lay.key: lay for lay in LAYOUTS}

MIN_SIZE = (520, 560)
ASPECT_RANGE = (0.45, 2.6)


def classify(width: float, height: float) -> str:
    if width < 700:
        return MINI
    if width < 900 and height >= width:
        return SNAP
    if width < 1100:
        return COMPACT
    if width < 1440:
        return STANDARD
    return WIDE


def fit_preset(key: str, screen_w: int, screen_h: int, margin: int = 40) -> tuple[int, int]:
    w, h = BY_KEY[key].preset
    return min(w, screen_w - margin), min(h, screen_h - margin)


def icon_of(label: str) -> str:
    """The leading symbol of a label ("🔗 Добавить подписку" -> "🔗")."""
    head = label.strip().split(" ")[0] if label.strip() else label
    return head if head and not head[0].isalnum() else label


def variants(full: str, short: Optional[str] = None, icon: Optional[str] = None) -> list[str]:
    return [full, short if short is not None else full, icon if icon is not None else icon_of(full)]
