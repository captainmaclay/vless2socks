"""Overview screenshots for checks, without showing any window (SYSTEM_PROFILE_SPEC.md, gui-background-tests rules).

The real Overview methods draw demo data (temp folders only: no real settings, profiles or shortcuts) on a
withdrawn Tk root; the canvas items are painted into PNGs with PIL. No window is mapped, the focus never moves.
Rounded shapes are drawn as plain rounded rectangles and emoji with Segoe UI Emoji, so the picture is close to,
not pixel-equal with, the real window.

    python tools/overview_shot.py <out_dir>      ->  overview_list.png, overview_groups.png, overview_profile_tab.png
"""
import sys
import tempfile
import tkinter.font as tkfont
from pathlib import Path
from unittest import mock

PROJ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ))
sys.path.insert(0, str(PROJ / "mods" / "profiles"))
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir())

import macui  # noqa: E402
macui.rounded_photo = lambda *a, **k: None       # rounded shapes as plain polygons with their fill colour
import gui, proxy_groups, settings_manager, system_profiles as sp  # noqa: E402
from tests import helpers  # noqa: E402
from tests.test_proxy_groups import _GroupsTestApp  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="sp_shot_"))
for p in (mock.patch.object(settings_manager, "SETTINGS_FILE", tmp / "settings.json"),
          mock.patch.object(sp, "STORE_FILE", tmp / "system_profiles.json"),
          mock.patch.object(sp, "SHORTCUT_DIRS", ()),
          mock.patch.object(sp, "CLI_BAT_DIR", tmp / "Proxy"),
          mock.patch.object(sp, "GUI_VBS_DIR", tmp / "herdr")):
    p.start()
(tmp / "Proxy").mkdir(); (tmp / "herdr").mkdir()

app = _GroupsTestApp()                            # withdrawn, never shown
W, H = 1160, 900
app.overview_canvas.config(width=W, height=H)
geo = [("🇷🇺", "Russia", "2.26.149.90"), ("🇷🇺", "Russia", "2.26.149.80"), ("🇺🇸", "United States", "66.151.34.182"),
       ("🇷🇺", "Russia", "5.83.150.97"), ("🇩🇪", "Germany", "185.13.159.159")]
for n, port in enumerate(range(1015, 1020), start=1):
    inst = gui.ProxyInstance(app, {"name": f"SystemProxy{n}", "url": "", "listen": f"127.0.0.1:{port}",
                                    "order": n, "system_proxy": True}, n - 1)
    inst.geo_info.update(flag=geo[n - 1][0], country=geo[n - 1][1], ip=geo[n - 1][2])
    inst.running, inst.healthy = n != 3, True
    app.instances.append(inst)
for port, name in ((1081, "FI FINLAND 3"), (1083, "FR FRANCE 1")):
    app.instances.append(gui.ProxyInstance(app, {"name": name, "url": "", "listen": f"127.0.0.1:{port}", "order": port}, len(app.instances)))

d = sp.empty()
for n, port in enumerate(range(1015, 1020), start=1):
    sp.create(d, pid=n, logical=n)
    sp.pin(d, n, port, [i.cfg for i in app.instances])
    (tmp / "Proxy" / f"Vendor_C_Socket_{port}.bat").write_text("x")
    (tmp / "herdr" / f"run_claude_gui_{n}.vbs").write_text("x")
sp.set_logical(d, 5, 1)
sp.set_email(d, 5, "five@example.com")
sp.set_email_manual(d, 4, "work account")
sp.set_manual_ip(d, 5, "185.13.159.159")
sp.create(d)
helpers.push_cards(app, d)                        # what mod "profiles" would push
helpers.push_tags(app, d)

# Bridge line (demo host IP): bridges 1081/1083, SystemProxy5 On-Bridge via :1081 but
# without egress (deep probe failed)
for inst in app.instances[5:]:
    inst.cfg["bridge"] = True                     # FI FINLAND 3 :1081 and FR FRANCE 1 :1083 are bridges
    inst.running, inst.healthy = True, True
app._host_ip, app._host_ip_at = "109.252.0.1", 1793600000.0
node5 = app.instances[4]
node5.cfg["on_bridge"], node5._bridge_port = True, 1081
node5._upstream_failures = gui.SELF_RECOVERY_FAIL_THRESHOLD
node5.healthy = False

# IP history (16): every SystemProxy confirmed 12 days ago and again 2 days ago; SystemProxy1..2
# re-checked in this run (green globe), the others show their last confirmed IP (gray globe)
import ip_history  # noqa: E402
mock.patch.object(ip_history, "STORE_FILE", tmp / "ip_history.json").start()
ip_history.reload()
for n, port in enumerate(range(1015, 1020), start=1):
    for ago in (12, 2):
        ip_history.record(port, True, geo[n - 1][2], geo[n - 1][1], geo[n - 1][0], now=1793600000.0 - ago * 86400)
    inst = app.instances[n - 1]
    if n <= 2:
        inst.geo_info["verified"], inst._ip_confirmed_at = True, 1793600000.0

PX_PER_PT = app.winfo_fpixels("1i") / 72
FONTS = {("Segoe UI", "normal"): "segoeui.ttf", ("Segoe UI", "bold"): "segoeuib.ttf",
         ("Consolas", "normal"): "consola.ttf", ("Consolas", "bold"): "consolab.ttf"}
_cache = {}


def pil_font(name, emoji=False):
    f = tkfont.Font(name=name, exists=True).actual()
    size = max(6, round(abs(f["size"]) * PX_PER_PT)) if f["size"] > 0 else abs(f["size"])
    file = "seguiemj.ttf" if emoji else FONTS.get((f["family"], f["weight"]), "segoeui.ttf")
    key = (file, size)
    if key not in _cache:
        _cache[key] = ImageFont.truetype(f"C:/Windows/Fonts/{file}", size)
    return _cache[key]


def is_emoji(ch):
    return ord(ch) > 0x2100 and ch not in "–—·№✓"


def draw_text(dr, x, y, text, font_name, fill, anchor):
    runs, cur, cur_e = [], "", None
    for ch in text:
        e = is_emoji(ch)
        if cur and e != cur_e:
            runs.append((cur, cur_e)); cur = ""
        cur, cur_e = cur + ch, e
    if cur:
        runs.append((cur, cur_e))
    widths = [dr.textlength(r, font=pil_font(font_name, e)) for r, e in runs]
    total = sum(widths)
    x0 = x if anchor in ("w", "nw", "sw") else x - total if anchor in ("e", "ne", "se") else x - total / 2
    for (r, e), w in zip(runs, widths):
        dr.text((x0, y), r, font=pil_font(font_name, e), fill=fill, anchor="lm", embedded_color=e)
        x0 += w


def rasterize(path):
    cv = app.overview_canvas
    app.update_idletasks()
    sr = [int(float(v)) for v in str(cv.cget("scrollregion")).split()] or [0, 0, W, H]
    h = min(max(sr[3], 200), 2000)
    img = Image.new("RGB", (W, h), gui.C.get("base", "#1e1e2e"))
    dr = ImageDraw.Draw(img)
    for item in cv.find_all():
        if cv.itemcget(item, "state") == "hidden":
            continue
        kind, c = cv.type(item), cv.coords(item)
        if kind == "rectangle":
            fill, outline = cv.itemcget(item, "fill") or None, cv.itemcget(item, "outline") or None
            dr.rectangle(c, fill=fill, outline=outline)
        elif kind == "polygon":
            xs, ys = c[0::2], c[1::2]
            dr.rounded_rectangle((min(xs), min(ys), max(xs), max(ys)), radius=(max(ys) - min(ys)) / 2.5,
                                 fill=cv.itemcget(item, "fill") or None)
        elif kind == "line":
            dr.line(c, fill=cv.itemcget(item, "fill"), width=max(1, int(float(cv.itemcget(item, "width")))))
        elif kind == "text":
            draw_text(dr, c[0], c[1], cv.itemcget(item, "text"), cv.itemcget(item, "font"),
                      cv.itemcget(item, "fill"), cv.itemcget(item, "anchor"))
    img.save(path)
    print("saved", path, img.size)


# WorkSpace (17): a demo WorkSpace1 with the group "Finland" (FI FINLAND 3) and SystemProxy5 sent by itself
import workspaces  # noqa: E402
fin = proxy_groups.create_group("Finland")
app.instances[5].set_group_membership(fin["id"], True)
demo_ws = workspaces.create()
workspaces.set_group(demo_ws["id"], fin["id"], True)
workspaces.set_proxy(app.instances[4].cfg, demo_ws["id"], True)

for mode, name in ((proxy_groups.VIEW_LIST, "list"), (proxy_groups.VIEW_GROUPS, "groups"),
                   (proxy_groups.group_view_mode(proxy_groups.PROFILE_CATEGORY_ID), "profile_tab"),
                   (workspaces.view_mode(demo_ws["id"]), "workspace")):
    app.overview_view_mode = mode
    app._render_overview(reset_scroll=True)
    rasterize(OUT / f"overview_{name}.png")
print("window ever mapped:", bool(app.winfo_ismapped()))
app.destroy()
