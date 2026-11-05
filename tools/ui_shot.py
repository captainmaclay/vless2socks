"""Pixel-exact screenshots of the real Tk windows for checks, without disturbing the user (gui-background-tests).

How: the window is put on screen at (0, 0) but fully transparent (layered, alpha 0), click-through
(WS_EX_TRANSPARENT), never activated (WS_EX_NOACTIVATE, SW_SHOWNOACTIVATE) and off the taskbar (TOOLWINDOW).
Being "on screen", Tk paints everything (a window at -32000 has its Canvas left blank); PrintWindow with
PW_RENDERFULLCONTENT then copies its own pixels - the user's windows on top never get into the picture.
Demo data only (tests/__init__ isolates every data file into a temp folder).

    python tools/ui_shot.py <out_dir> [overview] [console]
        overview      -> overview_select.png   (Overview, "☑ Выделить" on, SystemProfile cards checked)
        console       -> console_S.png, console_M.png, console_L.png  (Пульт, selection mode on)
From WSL:
    cmd.exe /c "cd /d C:\\proj\\vless2socks && .venv\\Scripts\\python.exe tools\\ui_shot.py %TEMP%\\v2s_shot"
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

PROJ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ))
sys.path.insert(0, str(PROJ / "mods" / "profiles"))

import tests  # noqa: E402,F401  - temp data files for everything below
import tkinter as tk  # noqa: E402
from PIL import Image  # noqa: E402

u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except OSError:
    pass

WS_EX = 0x08000000 | 0x80 | 0x20 | 0x80000        # NOACTIVATE | TOOLWINDOW | TRANSPARENT | LAYERED


def show_invisible(root: tk.Misc, w: int, h: int) -> int:
    """Map the window transparent, click-through and inactive; returns its frame hwnd."""
    root.attributes("-alpha", 0.0)
    root.geometry(f"{w}x{h}+0+0")
    root.update_idletasks()
    hwnd = u32.GetParent(root.winfo_id()) or root.winfo_id()
    u32.SetWindowLongW(hwnd, -20, u32.GetWindowLongW(hwnd, -20) | WS_EX)
    u32.ShowWindow(hwnd, 4)                         # SW_SHOWNOACTIVATE
    root.deiconify()
    root.attributes("-alpha", 0.0)
    settle(root)
    return hwnd


def settle(root: tk.Misc, n: int = 25) -> None:
    for _ in range(n):
        root.update()
        time.sleep(0.03)


class _BIH(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("x", ctypes.c_long), ("y", ctypes.c_long),
                ("clrUsed", wintypes.DWORD), ("clrImportant", wintypes.DWORD)]


def grab(hwnd: int, path: Path) -> Path:
    """The window's own pixels (PrintWindow, PW_RENDERFULLCONTENT) -> PNG."""
    r = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    hdc = u32.GetWindowDC(hwnd)
    mdc = g32.CreateCompatibleDC(hdc)
    bmp = g32.CreateCompatibleBitmap(hdc, w, h)
    g32.SelectObject(mdc, bmp)
    u32.PrintWindow(hwnd, mdc, 2)
    bi = _BIH(ctypes.sizeof(_BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    g32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB").save(path)
    g32.DeleteObject(bmp)
    g32.DeleteDC(mdc)
    u32.ReleaseDC(hwnd, hdc)
    return path


def shot_overview(out: Path) -> list:
    import gui
    import i18n
    import system_profiles as sp
    from tests import helpers
    from tests.test_proxy_groups import _GroupsTestApp
    i18n.set_language("ru")
    app = _GroupsTestApp()
    app.configure(bg=gui.C["bg"])
    app.overview_canvas.configure(bg=gui.C["bg"])
    bar = tk.Frame(app, bg=gui.C["bg"])
    bar.pack(before=app.overview_canvas, fill=tk.X)
    gui.MacButton(bar, text=gui.t("btn_select_mode"), variant="violet").pack(side=tk.LEFT, padx=6, pady=6)
    gui.MacButton(bar, text=gui.t("btn_select_mode"), variant="violet", selected=True).pack(side=tk.LEFT, padx=6)
    gui.MacButton(bar, text=gui.t("btn_update_wsl_gui"), variant="violet").pack(side=tk.LEFT, padx=6)
    gui.MacButton(bar, text=gui.t("btn_update_wsl_gui"), variant="violet", state=tk.DISABLED).pack(side=tk.LEFT, padx=6)
    d = sp.empty()
    for pid in (1, 2, 3):
        sp.create(d, pid=pid, logical=pid)
    sp.save(d)
    helpers.push_cards(app, sp.load(), lang="ru")     # what mod "profiles" would push
    app._selection_mode = True
    app._selected_mod = {"profiles": {"1", "3"}}
    hwnd = show_invisible(app, 1100, 640)
    app.refresh_overview()
    settle(app, 10)
    p = grab(hwnd, out / "overview_select.png")
    app.destroy()
    return [p]


def shot_console(out: Path) -> list:
    import profiles_console as pc
    pc.ProfilesConsole._start_server = lambda self: None     # no port 10198, no tray, no live refresh
    pc.ProfilesConsole._start_tray = lambda self: None
    pc.ProfilesConsole.refresh = lambda self: None
    pc.ProfilesConsole._start_workers = lambda self: None    # nothing reaches the running app (10199)
    pc.CardsPusher.start = lambda self: self
    real_tk = tk.Tk

    def quiet_tk(*a, **k):
        r = real_tk(*a, **k)
        r.withdraw()
        return r
    tk.Tk = quiet_tk
    try:
        c = pc.ProfilesConsole()
    finally:
        tk.Tk = real_tk
    rows = [{"id": i, "logical": i, "sid": f"Profile-{i}", "user_name": "", "name": f"Profile-{i}", "node_sid": "",
             "dnd_pos": None, "email": f"user{i}@example.com", "port": 1014 + i, "node": f"SystemProxy{i}",
             "ip": f"10.0.0.{i}", "country": "Finland", "dot": pc.C["green"], "ip_confirmed": True, "ip_at": 0,
             "running": True, "on_bridge": False, "bridge": None,
             "installed": {"cli": True, "gui": i != 3, "wslcli": True, "chrome": True}} for i in (1, 2, 3)]
    c._apply(rows, True, "")
    c.toggle_selecting()
    c.toggle_selected(1)
    c.toggle_selected(3)
    hwnd = show_invisible(c.root, pc.px(410), pc.px(560))
    shots = []
    for key, spec in pc.SIZES.items():
        c.set_size(key)
        c.root.geometry(f"{pc.px(spec['width'])}x{pc.px(560)}+0+0")
        c._sig = None
        c.render()
        settle(c.root, 12)
        shots.append(grab(hwnd, out / f"console_{spec['label']}.png"))
    c.root.destroy()
    return shots


def main(argv: list) -> int:
    out = Path(argv[1]) if len(argv) > 1 else Path.cwd() / "ui_shots"
    which = argv[2:] or ["overview", "console"]
    done = []
    if "overview" in which:
        done += shot_overview(out)
    if "console" in which:
        done += shot_console(out)
    for p in done:
        print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
