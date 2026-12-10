#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified HiDPI glass floating toast notifications for vless2socks.

Renders supersampled RGBA cards with Pillow (soft multi-layer drop shadow, rounded corners,
subtle dark-glass gradient, ambient status glow, crisp vector status medallion, pill badge,
and smooth bottom countdown bar) and displays them via native Win32 UpdateLayeredWindow
(per-pixel alpha, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST).

Key properties:
- Zero focus steal (ShowWindow SW_SHOWNOACTIVATE + WM_MOUSEACTIVATE -> MA_NOACTIVATE).
- Fast startup (~50 ms), zero white flash, crystal-clear on 100%-200%+ HiDPI displays.
- Automatic vertical stacking across independent detached toast processes.
- Mouse hover pauses auto-dismiss countdown and highlights the close button; click dismisses.
- Headless `--shot <path.png>` renders the exact RGBA card to PNG without showing any window.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any, Optional

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# ── Palette & geometry constants (logical dp at 96 DPI = 1.0) ────────────────────────────────

CARD_W_DP = 408
CARD_H_DP = 106
CARD_RADIUS_DP = 15
PAD_L_DP = 18
PAD_T_DP = 14
PAD_R_DP = 18
PAD_B_DP = 26
WIN_W_DP = CARD_W_DP + PAD_L_DP + PAD_R_DP
WIN_H_DP = CARD_H_DP + PAD_T_DP + PAD_B_DP
STACK_GAP_DP = 10
MARGIN_RIGHT_DP = 18
MARGIN_BOTTOM_DP = 14

SLIDE_IN_MS = 220
FADE_OUT_MS = 210
DEFAULT_DURATION_MS = {
    "success": 4200,
    "error": 5500,
    "warning": 5000,
    "info": 3600,
}

THEMES: dict[str, dict[str, Any]] = {
    "success": {
        "accent": (48, 209, 88),
        "glyph": (74, 232, 132),
        "glow": (48, 209, 88, 42),
        "medallion_fill": (38, 196, 94, 34),
        "medallion_ring": (56, 222, 120, 135),
        "sub_text": (110, 231, 183, 245),
        "bar": (52, 211, 153, 200),
        "rim_tint": (52, 211, 153, 36),
    },
    "error": {
        "accent": (255, 69, 58),
        "glyph": (255, 102, 94),
        "glow": (255, 69, 58, 48),
        "medallion_fill": (255, 69, 58, 38),
        "medallion_ring": (255, 98, 90, 150),
        "sub_text": (253, 164, 175, 248),
        "bar": (255, 86, 78, 210),
        "rim_tint": (255, 86, 78, 56),
    },
    "warning": {
        "accent": (251, 191, 36),
        "glyph": (253, 206, 74),
        "glow": (251, 191, 36, 42),
        "medallion_fill": (251, 191, 36, 34),
        "medallion_ring": (251, 191, 36, 140),
        "sub_text": (253, 230, 138, 245),
        "bar": (251, 191, 36, 200),
        "rim_tint": (251, 191, 36, 44),
    },
    "info": {
        "accent": (56, 161, 255),
        "glyph": (104, 185, 255),
        "glow": (56, 161, 255, 42),
        "medallion_fill": (56, 161, 255, 34),
        "medallion_ring": (96, 165, 250, 140),
        "sub_text": (147, 197, 253, 245),
        "bar": (56, 161, 255, 200),
        "rim_tint": (96, 165, 250, 42),
    },
}

_STATUS_ALIASES = {
    "ok": "success",
    "success": "success",
    "failure": "error",
    "fail": "error",
    "error": "error",
    "warn": "warning",
    "warning": "warning",
    "info": "info",
}

_PAREN_SUFFIX_RE = re.compile(r"^(.*?)(\s+\([^()]{1,36}\))$")


def normalize_status(status: str) -> str:
    return _STATUS_ALIASES.get(str(status or "success").strip().lower(), "success")


def _detect_host_name() -> str:
    try:
        if "lite" in str(_ROOT.name).lower():
            return "vless2socksLite"
    except Exception:
        pass
    try:
        from vless2socks import __title__  # type: ignore[attr-defined]
        if __title__:
            return str(__title__)
    except Exception:
        pass
    return "vless2socks"


# ── Font loading & text helpers ──────────────────────────────────────────────────────────────

_FONT_CACHE: dict[tuple[str, int], Any] = {}


def _find_font_file(weight: str) -> Optional[str]:
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = {
        "bold": ("segoeuib.ttf", "seguisb.ttf", "segoeui.ttf", "arialbd.ttf"),
        "semibold": ("seguisb.ttf", "segoeuib.ttf", "segoeui.ttf", "arialbd.ttf"),
        "regular": ("segoeui.ttf", "seguisb.ttf", "arial.ttf"),
        "mono": ("consolab.ttf", "consola.ttf", "segoeuib.ttf"),
    }.get(weight, ("segoeui.ttf",))
    for name in candidates:
        p = fonts_dir / name
        if p.exists():
            return str(p)
    return None


def _load_font(weight: str, px_size: int):
    from PIL import ImageFont

    size = max(8, int(round(px_size)))
    key = (weight, size)
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    path = _find_font_file(weight)
    try:
        font = ImageFont.truetype(path, size) if path else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _text_width(draw, text: str, font) -> float:
    if not text:
        return 0.0
    try:
        return float(draw.textlength(text, font=font))
    except Exception:
        bbox = draw.textbbox((0, 0), text, font=font)
        return float(bbox[2] - bbox[0])


def _ellipsize(draw, text: str, font, max_w: float) -> str:
    text = str(text or "").strip()
    if not text or max_w <= 12:
        return ""
    if _text_width(draw, text, font) <= max_w:
        return text
    ell = "…"
    ell_w = _text_width(draw, ell, font)
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _text_width(draw, text[:mid].rstrip(), font) + ell_w <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + ell) if lo > 0 else ell


# ── Pillow supersampled HiDPI renderer ───────────────────────────────────────────────────────

def _rounded_mask(w: int, h: int, box: tuple[int, int, int, int], radius: int, ss: int = 2):
    from PIL import Image, ImageDraw

    mw, mh = w * ss, h * ss
    m = Image.new("L", (mw, mh), 0)
    d = ImageDraw.Draw(m)
    x0, y0, x1, y1 = (v * ss for v in box)
    d.rounded_rectangle((x0, y0, x1 - 1, y1 - 1), radius=radius * ss, fill=255)
    return m.resize((w, h), Image.Resampling.LANCZOS)


def _draw_status_glyph(size_px: int, status: str, theme: dict[str, Any]):
    """Render crisp 2x supersampled circular glass medallion + status vector icon."""
    from PIL import Image, ImageDraw

    ss = 2
    s = size_px * ss
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    inset = max(2, int(round(1.5 * ss)))
    ring_w = max(2, int(round(1.35 * ss)))
    d.ellipse(
        (inset, inset, s - inset - 1, s - inset - 1),
        fill=theme["medallion_fill"],
        outline=theme["medallion_ring"],
        width=ring_w,
    )

    # Subtle top-inner specular arc on medallion
    d.arc(
        (inset + ring_w, inset + ring_w, s - inset - ring_w - 1, s - inset - ring_w - 1),
        start=210,
        end=330,
        fill=(255, 255, 255, 58),
        width=max(1, ss),
    )

    col = (*theme["glyph"], 255)
    stroke = max(3, int(round(size_px * 0.088 * ss)))
    cx, cy = s * 0.5, s * 0.5

    def _round_seg(p0: tuple[float, float], p1: tuple[float, float]) -> None:
        d.line((p0, p1), fill=col, width=stroke)
        r = stroke * 0.5
        for px, py in (p0, p1):
            d.ellipse((px - r, py - r, px + r, py + r), fill=col)

    if status == "success":
        p1 = (s * 0.30, s * 0.52)
        p2 = (s * 0.44, s * 0.66)
        p3 = (s * 0.71, s * 0.36)
        _round_seg(p1, p2)
        _round_seg(p2, p3)
    elif status == "error":
        off = s * 0.17
        _round_seg((cx - off, cy - off), (cx + off, cy + off))
        _round_seg((cx + off, cy - off), (cx - off, cy + off))
    elif status == "warning":
        _round_seg((cx, s * 0.30), (cx, s * 0.54))
        dr = stroke * 0.62
        d.ellipse((cx - dr, s * 0.66 - dr, cx + dr, s * 0.66 + dr), fill=col)
    else:  # info
        dr = stroke * 0.60
        d.ellipse((cx - dr, s * 0.31 - dr, cx + dr, s * 0.31 + dr), fill=col)
        _round_seg((cx, s * 0.45), (cx, s * 0.69))

    return img.resize((size_px, size_px), Image.Resampling.LANCZOS)


def _draw_close_icon(size_px: int, hover: bool):
    from PIL import Image, ImageDraw

    ss = 2
    s = size_px * ss
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if hover:
        d.ellipse((0, 0, s - 1, s - 1), fill=(255, 255, 255, 30))
    col = (241, 245, 249, 230) if hover else (148, 163, 184, 130)
    w = max(2, int(round(1.5 * ss)))
    m = s * 0.31
    d.line((m, m, s - m, s - m), fill=col, width=w)
    d.line((s - m, m, m, s - m), fill=col, width=w)
    return img.resize((size_px, size_px), Image.Resampling.LANCZOS)


def render_toast_image(
    status: str = "success",
    app_label: str = "",
    main_text: str = "",
    sub_text: str = "",
    *,
    badge_text: str = "",
    scale: float = 1.0,
    progress: float = 1.0,
    hover: bool = False,
):
    """Render the full RGBA toast image (including soft drop shadow padding) at physical DPI `scale`."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter

    st = normalize_status(status)
    theme = THEMES[st]
    sc = max(1.0, float(scale))

    def px(dp: float) -> int:
        return max(1, int(round(dp * sc)))

    pad_l, pad_t, pad_r, pad_b = px(PAD_L_DP), px(PAD_T_DP), px(PAD_R_DP), px(PAD_B_DP)
    card_w, card_h = px(CARD_W_DP), px(CARD_H_DP)
    radius = px(CARD_RADIUS_DP)
    win_w = card_w + pad_l + pad_r
    win_h = card_h + pad_t + pad_b

    cx0, cy0 = pad_l, pad_t
    cx1, cy1 = pad_l + card_w, pad_t + card_h

    canvas = Image.new("RGBA", (win_w, win_h), (0, 0, 0, 0))

    # 1. Soft two-stage drop shadow (ambient + contact)
    sh1 = Image.new("RGBA", (win_w, win_h), (0, 0, 0, 0))
    d_sh1 = ImageDraw.Draw(sh1)
    d_sh1.rounded_rectangle(
        (cx0 + px(1), cy0 + px(7), cx1 - px(1), cy1 + px(7)),
        radius=radius,
        fill=(0, 0, 0, 128),
    )
    sh1 = sh1.filter(ImageFilter.GaussianBlur(radius=px(12)))
    canvas = Image.alpha_composite(canvas, sh1)

    sh2 = Image.new("RGBA", (win_w, win_h), (0, 0, 0, 0))
    d_sh2 = ImageDraw.Draw(sh2)
    d_sh2.rounded_rectangle(
        (cx0, cy0 + px(2), cx1, cy1 + px(2)),
        radius=radius,
        fill=(0, 0, 0, 96),
    )
    sh2 = sh2.filter(ImageFilter.GaussianBlur(radius=px(3.5)))
    canvas = Image.alpha_composite(canvas, sh2)

    # 2. Card surface (dark glass vertical gradient clipped to crisp rounded mask)
    card_mask = _rounded_mask(win_w, win_h, (cx0, cy0, cx1, cy1), radius, ss=2)

    card_surface = Image.new("RGBA", (win_w, win_h), (0, 0, 0, 0))
    grad = Image.new("RGBA", (1, card_h))
    top_rgba = (33, 38, 50, 245) if not hover else (38, 44, 58, 248)
    bot_rgba = (21, 24, 33, 248) if not hover else (25, 29, 40, 250)
    for y in range(card_h):
        t = y / max(1, card_h - 1)
        r = int(top_rgba[0] + (bot_rgba[0] - top_rgba[0]) * t)
        g = int(top_rgba[1] + (bot_rgba[1] - top_rgba[1]) * t)
        b = int(top_rgba[2] + (bot_rgba[2] - top_rgba[2]) * t)
        a = int(top_rgba[3] + (bot_rgba[3] - top_rgba[3]) * t)
        grad.putpixel((0, y), (r, g, b, a))
    grad_full = grad.resize((card_w, card_h), Image.Resampling.BILINEAR)
    card_surface.paste(grad_full, (cx0, cy0))

    # 3. Ambient radial status glow near the left medallion (clipped inside card)
    glow_layer = Image.new("RGBA", (win_w, win_h), (0, 0, 0, 0))
    d_glow = ImageDraw.Draw(glow_layer)
    gx = cx0 + px(42)
    gy = cy0 + card_h // 2
    gr_x, gr_y = px(78), px(62)
    d_glow.ellipse((gx - gr_x, gy - gr_y, gx + gr_x, gy + gr_y), fill=theme["glow"])
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=px(28)))
    card_surface = Image.alpha_composite(card_surface, glow_layer)

    # 4. Crisp bottom progress bar (inside card rounded clip)
    prog = max(0.0, min(1.0, float(progress)))
    bar_h = max(2, px(2.5))
    if prog > 0.005:
        bar_layer = Image.new("RGBA", (win_w, win_h), (0, 0, 0, 0))
        d_bar = ImageDraw.Draw(bar_layer)
        # Subtle full-width track
        d_bar.rectangle((cx0, cy1 - bar_h, cx1, cy1), fill=(255, 255, 255, 14))
        fill_w = max(1, int(round(card_w * prog)))
        d_bar.rectangle((cx0, cy1 - bar_h, cx0 + fill_w, cy1), fill=theme["bar"])
        card_surface = Image.alpha_composite(card_surface, bar_layer)

    # Apply rounded mask to card surface
    surf_a = card_surface.getchannel("A")
    card_surface.putalpha(ImageChops.multiply(surf_a, card_mask))
    canvas = Image.alpha_composite(canvas, card_surface)

    # 5. Crisp 2x supersampled glass border + top specular rim highlight
    ss = 2
    rim = Image.new("RGBA", (win_w * ss, win_h * ss), (0, 0, 0, 0))
    d_rim = ImageDraw.Draw(rim)
    bx0, by0, bx1, by1 = cx0 * ss, cy0 * ss, cx1 * ss - 1, cy1 * ss - 1
    rim_w = max(2, int(round(1.1 * sc * ss)))
    # Outer dark crisp hairline
    d_rim.rounded_rectangle((bx0, by0, bx1, by1), radius=radius * ss, outline=(0, 0, 0, 120), width=rim_w)
    # Inner bright glass border + subtle status rim tint
    in_off = max(1, int(round(0.8 * sc * ss)))
    d_rim.rounded_rectangle(
        (bx0 + in_off, by0 + in_off, bx1 - in_off, by1 - in_off),
        radius=max(2, radius * ss - in_off),
        outline=(255, 255, 255, 32 if not hover else 46),
        width=rim_w,
    )
    d_rim.rounded_rectangle(
        (bx0 + in_off, by0 + in_off, bx1 - in_off, by1 - in_off),
        radius=max(2, radius * ss - in_off),
        outline=theme["rim_tint"],
        width=rim_w,
    )
    # Top edge specular highlight line
    hl_margin = int(round((CARD_RADIUS_DP + 2) * sc * ss))
    d_rim.line(
        (bx0 + hl_margin, by0 + in_off, bx1 - hl_margin, by0 + in_off),
        fill=(255, 255, 255, 58),
        width=max(1, int(round(1.0 * sc * ss))),
    )
    rim_ds = rim.resize((win_w, win_h), Image.Resampling.LANCZOS)
    canvas = Image.alpha_composite(canvas, rim_ds)

    # 6. Status medallion (left column)
    med_size = px(40)
    med = _draw_status_glyph(med_size, st, theme)
    med_x = cx0 + px(16)
    med_y = cy0 + (card_h - bar_h - med_size) // 2
    canvas.alpha_composite(med, (med_x, med_y))

    # 7. Close button (top-right inside card)
    close_sz = px(20)
    close_x = cx1 - px(12) - close_sz
    close_y = cy0 + px(11)
    canvas.alpha_composite(_draw_close_icon(close_sz, hover=hover), (close_x, close_y))

    # 8. Text content (right column)
    text_x = med_x + med_size + px(14)
    text_right = close_x - px(8)
    max_text_w = max(40, text_right - text_x)

    d = ImageDraw.Draw(canvas)
    f_badge = _load_font("semibold", int(round(10.5 * sc)))
    f_app = _load_font("semibold", int(round(11.5 * sc)))
    f_main = _load_font("bold", int(round(14.5 * sc)))
    f_main_muted = _load_font("semibold", int(round(13.0 * sc)))
    f_sub = _load_font("regular", int(round(11.0 * sc)))

    # Row 1: pill badge + app_label
    row1_y = cy0 + px(14)
    cur_x = text_x
    badge_str = str(badge_text or _detect_host_name()).strip()
    if badge_str:
        b_pad_x = px(8)
        b_h = px(20)
        b_tw = _text_width(d, badge_str, f_badge)
        b_w = int(math.ceil(b_tw)) + b_pad_x * 2
        # Supersampled pill
        pill_ss = 2
        pill = Image.new("RGBA", (b_w * pill_ss, b_h * pill_ss), (0, 0, 0, 0))
        dp = ImageDraw.Draw(pill)
        dp.rounded_rectangle(
            (0, 0, b_w * pill_ss - 1, b_h * pill_ss - 1),
            radius=(b_h * pill_ss) // 2,
            fill=(56, 139, 253, 38),
            outline=(96, 165, 250, 74),
            width=max(1, int(round(1.0 * sc * pill_ss))),
        )
        canvas.alpha_composite(pill.resize((b_w, b_h), Image.Resampling.LANCZOS), (cur_x, row1_y))
        d = ImageDraw.Draw(canvas)
        d.text(
            (cur_x + b_pad_x, row1_y + b_h * 0.5 - 0.8 * sc),
            badge_str,
            font=f_badge,
            fill=(125, 196, 255, 250),
            anchor="lm",
        )
        cur_x += b_w + px(8)

    if app_label and app_label.strip().lower() != badge_str.lower():
        avail_app = max(24, text_right - cur_x)
        app_ell = _ellipsize(d, app_label, f_app, avail_app)
        if app_ell:
            d.text(
                (cur_x, row1_y + px(10) - 0.5 * sc),
                app_ell,
                font=f_app,
                fill=(203, 213, 225, 240),
                anchor="lm",
            )

    # Row 2: Hero main_text (optionally dim trailing "(Country)" for crisp hierarchy)
    row2_y = cy0 + px(52)
    main_raw = str(main_text or "").strip()
    if main_raw:
        m = _PAREN_SUFFIX_RE.match(main_raw)
        if m and m.group(1).strip():
            head, tail = m.group(1), m.group(2)
            head_w = _text_width(d, head, f_main)
            tail_w = _text_width(d, tail, f_main_muted)
            if head_w + tail_w <= max_text_w:
                d.text((text_x, row2_y), head, font=f_main, fill=(248, 250, 252, 255), anchor="lm")
                d.text(
                    (text_x + head_w, row2_y + px(0.5)),
                    tail,
                    font=f_main_muted,
                    fill=(148, 163, 184, 240),
                    anchor="lm",
                )
            else:
                ell_main = _ellipsize(d, main_raw, f_main, max_text_w)
                d.text((text_x, row2_y), ell_main, font=f_main, fill=(248, 250, 252, 255), anchor="lm")
        else:
            ell_main = _ellipsize(d, main_raw, f_main, max_text_w)
            d.text((text_x, row2_y), ell_main, font=f_main, fill=(248, 250, 252, 255), anchor="lm")

    # Row 3: Subtitle
    row3_y = cy0 + px(79)
    sub_raw = str(sub_text or "").strip()
    if sub_raw:
        sub_ell = _ellipsize(d, sub_raw, f_sub, max_text_w + px(12))
        d.text((text_x, row3_y), sub_ell, font=f_sub, fill=theme["sub_text"], anchor="lm")

    return canvas


def _overlay_progress_bar(base_img, status: str, scale: float, progress: float):
    """Fast incremental update of the bottom progress bar onto a pre-rendered card image."""
    from PIL import Image, ImageChops, ImageDraw

    st = normalize_status(status)
    theme = THEMES[st]
    sc = max(1.0, float(scale))

    def px(dp: float) -> int:
        return max(1, int(round(dp * sc)))

    pad_l, pad_t = px(PAD_L_DP), px(PAD_T_DP)
    card_w, card_h = px(CARD_W_DP), px(CARD_H_DP)
    radius = px(CARD_RADIUS_DP)
    cx0, cy0 = pad_l, pad_t
    cx1, cy1 = pad_l + card_w, pad_t + card_h
    bar_h = max(2, px(2.5))

    out = base_img.copy()
    win_w, win_h = out.size
    mask = _rounded_mask(win_w, win_h, (cx0, cy0, cx1, cy1), radius, ss=2)

    strip = Image.new("RGBA", (win_w, win_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(strip)
    # Cover previous bar cleanly with card bottom color + subtle track
    d.rectangle((cx0, cy1 - bar_h, cx1, cy1), fill=(21, 24, 33, 248))
    d.rectangle((cx0, cy1 - bar_h, cx1, cy1), fill=(255, 255, 255, 14))
    prog = max(0.0, min(1.0, float(progress)))
    if prog > 0.005:
        fill_w = max(1, int(round(card_w * prog)))
        d.rectangle((cx0, cy1 - bar_h, cx0 + fill_w, cy1), fill=theme["bar"])

    strip_a = strip.getchannel("A")
    strip.putalpha(ImageChops.multiply(strip_a, mask))
    # Paste only the bottom bar strip region for speed, keeping bottom 1px glass rim intact
    inset_y = max(1, px(1))
    box = (cx0 + inset_y, cy1 - bar_h - 1, cx1 - inset_y, cy1 - inset_y)
    if box[2] > box[0] and box[3] > box[1]:
        out_crop = out.crop(box)
        str_crop = strip.crop(box)
        out.paste(Image.alpha_composite(out_crop, str_crop), (box[0], box[1]))
    return out


# ── Multi-toast vertical slot allocator (inter-process via %TEMP%) ───────────────────────────

_SLOTS_FILE = Path(tempfile.gettempdir()) / "v2s_toast_slots.json"
_MAX_SLOTS = 5
_SLOT_TTL_S = 18.0


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD(0)
            if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return True
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def _claim_slot() -> tuple[int, str]:
    now = time.time()
    token = f"{os.getpid()}-{int(now * 1000)}"
    entries: dict[str, dict[str, Any]] = {}
    try:
        if _SLOTS_FILE.exists():
            raw = json.loads(_SLOTS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if not isinstance(v, dict):
                        continue
                    ts = float(v.get("ts") or 0)
                    pid = int(v.get("pid") or 0)
                    if (now - ts) < _SLOT_TTL_S and _pid_alive(pid):
                        entries[str(k)] = v
    except Exception:
        entries = {}

    used = {int(v.get("slot", -1)) for v in entries.values()}
    slot = 0
    while slot in used and slot < _MAX_SLOTS:
        slot += 1
    entries[token] = {"slot": slot, "pid": os.getpid(), "ts": now}
    try:
        tmp = _SLOTS_FILE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(entries), encoding="utf-8")
        os.replace(tmp, _SLOTS_FILE)
    except Exception:
        pass
    return slot, token


def _release_slot(token: str) -> None:
    if not token:
        return
    try:
        if not _SLOTS_FILE.exists():
            return
        raw = json.loads(_SLOTS_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and token in raw:
            raw.pop(token, None)
            tmp = _SLOTS_FILE.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(raw), encoding="utf-8")
            os.replace(tmp, _SLOTS_FILE)
    except Exception:
        pass


# ── Native Win32 UpdateLayeredWindow display engine ──────────────────────────────────────────

def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        u32 = ctypes.windll.user32
        u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _system_dpi_scale() -> float:
    if sys.platform != "win32":
        return 1.0
    try:
        u32 = ctypes.windll.user32
        u32.GetDpiForSystem.restype = wintypes.UINT
        dpi = int(u32.GetDpiForSystem())
        if 72 <= dpi <= 480:
            return dpi / 96.0
    except Exception:
        pass
    try:
        u32 = ctypes.windll.user32
        g32 = ctypes.windll.gdi32
        hdc = u32.GetDC(None)
        if hdc:
            dpi = int(g32.GetDeviceCaps(hdc, 88))  # LOGPIXELSX
            u32.ReleaseDC(None, hdc)
            if 72 <= dpi <= 480:
                return dpi / 96.0
    except Exception:
        pass
    return 1.0


def _work_area() -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) of primary monitor work area (above taskbar)."""
    rect = wintypes.RECT()
    u32 = ctypes.windll.user32
    u32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    u32.SystemParametersInfoW.restype = wintypes.BOOL
    if u32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    sw = int(u32.GetSystemMetrics(0))
    sh = int(u32.GetSystemMetrics(1))
    return 0, 0, sw, max(100, sh - 48)


def _pil_to_premultiplied_bgra(img) -> bytes:
    """Convert RGBA PIL image to premultiplied BGRA bytes required by Win32 UpdateLayeredWindow."""
    from PIL import Image

    premul = img.convert("RGBa")
    r, g, b, a = premul.split()
    return Image.merge("RGBA", (b, g, r, a)).tobytes()


def _show_win32_layered_toast(
    status: str,
    app_label: str,
    main_text: str,
    sub_text: str,
    *,
    badge_text: str = "",
    duration_ms: Optional[int] = None,
    position: str = "bottom-right",
    invisible: bool = False,
) -> bool:
    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32
    k32 = ctypes.windll.kernel32

    LRESULT = ctypes.c_ssize_t
    WPARAM = ctypes.c_size_t
    LPARAM = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_ubyte),
            ("BlendFlags", ctypes.c_ubyte),
            ("SourceConstantAlpha", ctypes.c_ubyte),
            ("AlphaFormat", ctypes.c_ubyte),
        ]

    class SIZE(ctypes.Structure):
        _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    u32.DefWindowProcW.restype = LRESULT
    u32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    u32.RegisterClassExW.restype = wintypes.ATOM
    u32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
    ]
    u32.CreateWindowExW.restype = wintypes.HWND
    u32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND, wintypes.HDC, ctypes.POINTER(POINT), ctypes.POINTER(SIZE),
        wintypes.HDC, ctypes.POINTER(POINT), wintypes.COLORREF,
        ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
    ]
    u32.UpdateLayeredWindow.restype = wintypes.BOOL
    u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    u32.SetTimer.restype = ctypes.c_size_t
    u32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    u32.DestroyWindow.argtypes = [wintypes.HWND]
    u32.PostQuitMessage.argtypes = [ctypes.c_int]
    u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    u32.GetMessageW.restype = wintypes.BOOL
    u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    u32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    u32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    u32.LoadCursorW.restype = wintypes.HANDLE
    u32.GetDC.argtypes = [wintypes.HWND]
    u32.GetDC.restype = wintypes.HDC
    u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]

    g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g32.CreateCompatibleDC.restype = wintypes.HDC
    g32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    g32.CreateDIBSection.restype = wintypes.HBITMAP
    g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g32.SelectObject.restype = wintypes.HGDIOBJ
    g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g32.DeleteDC.argtypes = [wintypes.HDC]
    k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    k32.GetModuleHandleW.restype = wintypes.HINSTANCE

    st = normalize_status(status)
    scale = _system_dpi_scale()
    hold_ms = int(duration_ms) if duration_ms is not None else DEFAULT_DURATION_MS[st]

    base_normal = render_toast_image(
        st, app_label, main_text, sub_text, badge_text=badge_text, scale=scale, progress=1.0, hover=False
    )
    base_hover = render_toast_image(
        st, app_label, main_text, sub_text, badge_text=badge_text, scale=scale, progress=1.0, hover=True
    )
    win_w, win_h = base_normal.size

    wl, wt, wr, wb = _work_area()
    slot_token = ""
    if position == "center":
        target_x = wl + (wr - wl - win_w) // 2
        target_y = wt + (wb - wt - win_h) // 2
    else:
        slot, slot_token = _claim_slot()
        margin_r = int(round(MARGIN_RIGHT_DP * scale))
        margin_b = int(round(MARGIN_BOTTOM_DP * scale))
        pad_r = int(round(PAD_R_DP * scale))
        pad_b = int(round(PAD_B_DP * scale))
        step_y = int(round((CARD_H_DP + STACK_GAP_DP) * scale))
        target_x = wr - win_w + pad_r - margin_r
        target_y = wb - win_h + pad_b - margin_b - slot * step_y
        if target_y < wt + int(round(8 * scale)):
            target_y = wt + int(round(8 * scale))

    slide_dx = int(round(26 * scale))
    drift_dy = int(round(10 * scale))

    # Create persistent DIBSection for fast frame uploads
    screen_dc = u32.GetDC(None)
    mem_dc = g32.CreateCompatibleDC(screen_dc)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = win_w
    bmi.bmiHeader.biHeight = -win_h  # top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0  # BI_RGB
    bits_ptr = ctypes.c_void_p()
    hbmp = g32.CreateDIBSection(screen_dc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
    old_bmp = g32.SelectObject(mem_dc, hbmp)

    def _upload_image(img) -> None:
        raw = _pil_to_premultiplied_bgra(img)
        ctypes.memmove(bits_ptr, raw, len(raw))

    _upload_image(base_normal)

    state: dict[str, Any] = {
        "phase": "in",
        "phase_t0": time.monotonic(),
        "hold_elapsed": 0.0,
        "last_tick": time.monotonic(),
        "hover": False,
        "last_bar_progress": 1.0,
        "cur_x": target_x + (0 if position == "center" else slide_dx),
        "cur_y": target_y,
        "alpha": 0,
        "closing": False,
    }

    WM_DESTROY = 0x0002
    WM_TIMER = 0x0113
    WM_LBUTTONDOWN = 0x0201
    WM_RBUTTONDOWN = 0x0204
    WM_MOUSEACTIVATE = 0x0021
    MA_NOACTIVATE = 3
    ULW_ALPHA = 0x00000002
    AC_SRC_OVER = 0
    AC_SRC_ALPHA = 1
    TIMER_ID = 1

    card_x0 = int(round(PAD_L_DP * scale))
    card_y0 = int(round(PAD_T_DP * scale))
    card_x1 = card_x0 + int(round(CARD_W_DP * scale))
    card_y1 = card_y0 + int(round(CARD_H_DP * scale))

    def _present(hwnd_val: int, x: int, y: int, alpha_val: int) -> None:
        pt_dst = POINT(int(x), int(y))
        sz = SIZE(win_w, win_h)
        pt_src = POINT(0, 0)
        eff_alpha = 0 if invisible else max(0, min(255, int(alpha_val)))
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, eff_alpha, AC_SRC_ALPHA)
        u32.UpdateLayeredWindow(
            hwnd_val,
            screen_dc,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            mem_dc,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )

    def _is_cursor_over_card() -> bool:
        pt = POINT()
        if not u32.GetCursorPos(ctypes.byref(pt)):
            return False
        lx = pt.x - state["cur_x"]
        ly = pt.y - state["cur_y"]
        return card_x0 <= lx <= card_x1 and card_y0 <= ly <= card_y1

    def _wnd_proc(hwnd_val, msg, wparam, lparam):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
            if state["phase"] != "out":
                state["phase"] = "out"
                state["phase_t0"] = time.monotonic()
            return 0
        if msg == WM_TIMER and wparam == TIMER_ID:
            now = time.monotonic()
            dt = max(0.0, min(0.2, now - state["last_tick"]))
            state["last_tick"] = now

            hover_now = _is_cursor_over_card()
            hover_changed = hover_now != state["hover"]
            state["hover"] = hover_now

            phase = state["phase"]
            if phase == "in":
                t = min(1.0, (now - state["phase_t0"]) / max(0.05, SLIDE_IN_MS / 1000.0))
                ease = 1.0 - (1.0 - t) ** 3
                dx = 0 if position == "center" else int(round(slide_dx * (1.0 - ease)))
                state["cur_x"] = target_x + dx
                state["cur_y"] = target_y
                state["alpha"] = int(round(255 * ease))
                if hover_changed:
                    _upload_image(base_hover if hover_now else base_normal)
                _present(hwnd_val, state["cur_x"], state["cur_y"], state["alpha"])
                if t >= 1.0:
                    state["phase"] = "hold"
                    state["phase_t0"] = now
                    state["hold_elapsed"] = 0.0
            elif phase == "hold":
                if not hover_now:
                    state["hold_elapsed"] += dt
                rem = max(0.0, 1.0 - state["hold_elapsed"] / max(0.2, hold_ms / 1000.0))
                if hover_changed or abs(rem - state["last_bar_progress"]) >= 0.008:
                    state["last_bar_progress"] = rem
                    base = base_hover if hover_now else base_normal
                    _upload_image(_overlay_progress_bar(base, st, scale, rem))
                    _present(hwnd_val, target_x, target_y, 255)
                if state["hold_elapsed"] * 1000.0 >= hold_ms:
                    state["phase"] = "out"
                    state["phase_t0"] = now
            elif phase == "out":
                t = min(1.0, (now - state["phase_t0"]) / max(0.05, FADE_OUT_MS / 1000.0))
                ease = t * t
                state["cur_x"] = target_x
                state["cur_y"] = target_y - int(round(drift_dy * ease))
                state["alpha"] = int(round(255 * (1.0 - ease)))
                _present(hwnd_val, state["cur_x"], state["cur_y"], state["alpha"])
                if t >= 1.0:
                    u32.KillTimer(hwnd_val, TIMER_ID)
                    u32.DestroyWindow(hwnd_val)
            return 0
        if msg == WM_DESTROY:
            u32.PostQuitMessage(0)
            return 0
        return u32.DefWindowProcW(hwnd_val, msg, wparam, lparam)

    wndproc_cb = WNDPROC(_wnd_proc)
    hinst = k32.GetModuleHandleW(None)
    cls_name = f"V2SGlassToast_{os.getpid()}_{int(time.monotonic() * 1000) & 0xFFFF}"

    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = wndproc_cb
    wc.hInstance = hinst
    wc.hCursor = u32.LoadCursorW(None, ctypes.c_void_p(32649))  # IDC_HAND
    wc.lpszClassName = cls_name

    hwnd = None
    try:
        u32.RegisterClassExW(ctypes.byref(wc))
        ex_style = 0x00080000 | 0x00000008 | 0x00000080 | 0x08000000
        # WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        if invisible:
            ex_style |= 0x00000020  # WS_EX_TRANSPARENT (click-through during invisible self-test)
        WS_POPUP = 0x80000000
        hwnd = u32.CreateWindowExW(
            ex_style,
            cls_name,
            "vless2socks-toast",
            WS_POPUP,
            state["cur_x"],
            state["cur_y"],
            win_w,
            win_h,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            return False

        _present(hwnd, state["cur_x"], state["cur_y"], 0)
        u32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        u32.SetTimer(hwnd, TIMER_ID, 16, None)  # ~60 fps

        msg = wintypes.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        return True
    finally:
        _release_slot(slot_token)
        try:
            g32.SelectObject(mem_dc, old_bmp)
            g32.DeleteObject(hbmp)
            g32.DeleteDC(mem_dc)
            u32.ReleaseDC(None, screen_dc)
        except Exception:
            pass


# ── Public API ───────────────────────────────────────────────────────────────────────────────

def show_toast(
    status: str = "success",
    app_label: str = "",
    main_text: str = "",
    sub_text: str = "",
    *,
    badge_text: str = "",
    duration_ms: Optional[int] = None,
    position: str = "bottom-right",
    shot_path: str = "",
    shot_scale: float = 2.0,
) -> bool:
    """Render and display a glass toast (or save to PNG when `shot_path` is provided)."""
    st = normalize_status(status)
    if shot_path:
        img = render_toast_image(
            st,
            app_label,
            main_text,
            sub_text,
            badge_text=badge_text,
            scale=shot_scale,
            progress=0.72,
            hover=False,
        )
        out = Path(shot_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(out))
        return True

    if sys.platform != "win32":
        return False

    return _show_win32_layered_toast(
        st,
        app_label,
        main_text,
        sub_text,
        badge_text=badge_text,
        duration_ms=duration_ms,
        position=position,
    )


def _find_pythonw() -> str:
    """Prefer the host venv pythonw.exe (which bundles Pillow), then current interpreter's pythonw."""
    candidates = [
        _ROOT / ".venv" / "Scripts" / "pythonw.exe",
        Path(sys.executable).resolve().parent / "pythonw.exe",
        Path(sys.executable),
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    return sys.executable


def spawn_toast(
    status: str = "success",
    app_label: str = "",
    main_text: str = "",
    sub_text: str = "",
    *,
    badge_text: str = "",
    duration_ms: Optional[int] = None,
    position: str = "bottom-right",
) -> bool:
    """Spawn a detached pythonw process to display the glass toast without blocking."""
    if sys.platform != "win32":
        return False
    pythonw = _find_pythonw()

    cmd = [
        pythonw,
        os.path.abspath(__file__),
        "--status", normalize_status(status),
        "--app-label", str(app_label or ""),
        "--main-text", str(main_text or ""),
        "--sub-text", str(sub_text or ""),
        "--badge", str(badge_text or _detect_host_name()),
        "--position", str(position or "bottom-right"),
    ]
    if duration_ms is not None:
        cmd.extend(["--duration-ms", str(int(duration_ms))])

    flags = 0x08000000 | 0x00000008 | 0x00000200  # CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(cmd, creationflags=flags, close_fds=True)
        return True
    except Exception:
        try:
            subprocess.Popen(cmd, close_fds=True)
            return True
        except Exception:
            return False


def render_preview_sheet(out_path: str, scale: float = 2.0) -> str:
    """Render a side-by-side preview sheet of all 4 toast styles on a dark wallpaper backdrop."""
    from PIL import Image, ImageDraw

    samples = [
        (
            "success",
            "Ktalk (:1889)",
            "IP: 144.31.184.101 (Finland)",
            "IP совпадает с Главный узел 2 · TUN v2s-system",
            "vless2socks",
            0.76,
            False,
        ),
        (
            "error",
            "Vendor C GUI (1016)",
            "Ошибка IP: 94.249.225.166",
            "Ожидался: 179.253.70.15 · Запуск заблокирован!",
            "GUI vless2socks",
            0.55,
            False,
        ),
        (
            "warning",
            "Discord (:1889)",
            "TUN не активен!",
            "Адаптер v2s-system не запущен — возможна утечка IP",
            "vless2socks",
            0.82,
            False,
        ),
        (
            "info",
            "vless2socks",
            "Программа уже запущена",
            "Окно перенесено на передний план · hover-состояние",
            "vless2socks",
            0.64,
            True,
        ),
    ]

    cards = [
        render_toast_image(st, app, main, sub, badge_text=badge, scale=scale, progress=prog, hover=hov)
        for st, app, main, sub, badge, prog, hov in samples
    ]
    cw, ch = cards[0].size
    pad = int(round(24 * scale))
    bg_w = cw * 2 + pad
    bg_h = ch * 2 + pad

    # Subtle dark desktop wallpaper gradient
    sheet = Image.new("RGBA", (bg_w, bg_h), (12, 16, 24, 255))
    d = ImageDraw.Draw(sheet)
    for y in range(bg_h):
        t = y / max(1, bg_h - 1)
        r = int(15 + 16 * t)
        g = int(20 + 18 * t)
        b = int(34 + 26 * t)
        d.line((0, y, bg_w, y), fill=(r, g, b, 255))

    positions = [
        (pad // 2, pad // 2),
        (pad // 2 + cw, pad // 2),
        (pad // 2, pad // 2 + ch),
        (pad // 2 + cw, pad // 2 + ch),
    ]
    for card, pos in zip(cards, positions):
        sheet.alpha_composite(card, pos)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(str(out))
    return str(out)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="vless2socks HiDPI glass floating toast.")
    parser.add_argument("--status", default="success")
    parser.add_argument("--app-label", default="Ktalk (:1889)")
    parser.add_argument("--main-text", default="IP: 144.31.184.101 (Finland)")
    parser.add_argument("--sub-text", default="IP совпадает с Главный узел 2 · TUN v2s-system")
    parser.add_argument("--badge", default="")
    parser.add_argument("--duration-ms", type=int, default=None)
    parser.add_argument("--position", choices=["bottom-right", "center"], default="bottom-right")
    parser.add_argument("--shot", default="", help="Render headless PNG and exit without showing a window")
    parser.add_argument("--shot-scale", type=float, default=2.0)
    parser.add_argument("--preview-sheet", default="", help="Render 4-state preview sheet PNG and exit")
    args = parser.parse_args(argv)

    if args.preview_sheet:
        render_preview_sheet(args.preview_sheet, scale=args.shot_scale)
        return 0

    if not args.shot:
        _enable_dpi_awareness()

    ok = show_toast(
        status=args.status,
        app_label=args.app_label,
        main_text=args.main_text,
        sub_text=args.sub_text,
        badge_text=args.badge,
        duration_ms=args.duration_ms,
        position=args.position,
        shot_path=args.shot,
        shot_scale=args.shot_scale,
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
