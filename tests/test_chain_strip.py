"""chain_strip.py: the chain picture shared by the mods "chains" and "apps" - built in a withdrawn Tk root (never
shown), roles, globes, the plus on both sides with the reason when it is off, rename in place, compact mode and
view_of from chains_model records and state.json."""

import re
import tkinter as tk
import tkinter.font
import unittest
from unittest import mock

import chain_strip
import chains_model
import globe_check
from chain_strip import ChainStrip, ChainView, HopView

NODES = [{"sid": "Proxy-1", "port": 1262, "name": "Финляндия", "running": True, "proto": "vless"},
         {"sid": "Proxy-240", "port": 1340, "name": "wg-NL-FREE-257", "running": True, "proto": "wireguard"},
         {"sid": "Proxy-7", "port": 1307, "name": "ovpn дом", "running": True, "proto": "openvpn"}]
APPS = {"watcher": True, "instances": [{"id": "i1", "name": "Приложение1", "auto": True, "apps": [
    {"sys": "discord1", "name": "Discord", "exe": "Discord.exe",
     "subs": [{"proto": "vless", "proxies": ["Proxy-1"]}]}]}]}
CHAIN = {"id": "chain-3", "name": "discord.wireguard", "auto": True, "port": 1903, "owner": "discord1",
         "hops": [{"kind": "group", "ref": "discord1.vless"}, {"kind": "proxy", "ref": "Proxy-240"}]}
STATE = {"chain-3": {"ok": True, "ping_ms": 412, "ip": "185.184.195.70", "flag": "🇳🇱",
                     "at": "2026-11-08T01:31:22", "hops": [True, True], "via": 1262, "error": "", "running": True}}


def demo_view(**kw) -> ChainView:
    v = ChainView(id="chain-3", name="discord.wireguard",
                  hops=[HopView("bridge1", "Discord · VLESS", "VLESS", True, note="через :1262"),
                        HopView("bridge2", "Финляндия", "VLESS", False),
                        HopView("выход", "wg-NL-FREE-257", "WireGuard", None, error="нет handshake")],
                  ok=True, ping_ms=412, ip="185.184.195.70", flag="🇳🇱", at="01:31", port=1903, running=True,
                  can_left=(False, "Discord · VLESS - группа приложения: она может быть только первым звеном"))
    for k, val in kw.items():
        setattr(v, k, val)
    return v


def fire(widget, sequence: str) -> None:
    """Run the Tk binding of `widget` for `sequence` as a click would (the root is never shown, so no real event)."""
    script = widget.bind(sequence)
    assert script, f"no binding {sequence} on {widget}"
    widget.tk.eval(re.sub(r"%.", "0", script))


class StripTest(unittest.TestCase):
    def setUp(self):
        import settings_manager
        settings_manager.set_setting("language", "ru")
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.calls = []

    def strip(self, view=None, **kw) -> ChainStrip:
        cb = dict(on_add_left=lambda: self.calls.append("left"), on_add_right=lambda: self.calls.append("right"),
                  on_hop_click=lambda i: self.calls.append(("click", i)),
                  on_hop_menu=lambda i, e: self.calls.append(("menu", i)),
                  on_rename=lambda name: self.calls.append(("rename", name)))
        cb.update(kw)
        s = ChainStrip(self.root, view or demo_view(), **cb)
        s.pack(fill=tk.X)
        self.root.update_idletasks()
        return s

    def test_roles_titles_and_order(self):
        s = self.strip()
        w = s.widgets
        self.assertEqual([w[f"badge:{i}"].cget("text").strip() for i in range(3)], ["bridge1", "bridge2", "выход"])
        self.assertEqual(w["hop_title:0"].cget("text"), "Discord · VLESS")
        self.assertEqual(w["hop_proto:0"].cget("text"), "VLESS · через :1262")
        self.assertEqual(w["hop_proto:2"].cget("text"), "WireGuard")
        self.assertEqual(w["hop_error:2"].cget("text"), "нет handshake")
        self.assertEqual(w["hop_error:2"].cget("fg"), chain_strip.C["red"])
        self.assertNotIn("hop_error:0", w)
        # left to right: the boxes are in grid columns in traffic order
        cols = [int(w[f"hop:{i}"].master.master.grid_info()["column"]) for i in range(3)]
        self.assertEqual(cols, sorted(cols))
        self.assertEqual(w["name"].cget("text"), "discord.wireguard")

    def test_globes(self):
        s = self.strip()
        w = s.widgets
        green, gray = chain_strip.C["green"], chain_strip.C["muted"]
        self.assertEqual([w[f"hop_globe:{i}"].cget("fg") for i in range(3)], [green, gray, gray])
        self.assertEqual(w["globe"].cget("fg"), green)
        self.assertEqual(w["total_globe"].cget("fg"), green)
        self.assertEqual(w["total"].cget("text"), "работает · 412 мс · 🇳🇱 185.184.195.70 · проверено 01:31")
        s.update_view(demo_view(ok=None, ping_ms=None, ip="", at="", error="bridge1 не отвечает"))
        self.assertEqual(w["globe"].cget("fg"), gray)
        self.assertEqual(s.widgets["total"].cget("text"), "не проверено")
        self.assertEqual(s.widgets["error"].cget("text"), "bridge1 не отвечает")
        self.assertTrue(s.widgets["error"].winfo_manager())
        s.update_view(demo_view(ok=False, ping_ms=None))
        self.assertTrue(s.widgets["total"].cget("text").startswith("не отвечает"))
        self.assertEqual(s.widgets["total"].cget("fg"), chain_strip.C["red"])
        self.assertFalse(s.widgets["error"].winfo_manager())

    def test_update_in_place_keeps_the_boxes(self):
        """Bug 08.11.2026 (the exit box blinked empty): a new state / NODE_LIST changes the same widgets, the boxes
        are not destroyed and made again; a different number of hops rebuilds them."""
        s = self.strip()
        w0 = {k: s.widgets[k] for k in ("hop:2", "hop_title:2", "hop_globe:2", "badge:2", "hop_proto:2")}
        cells = list(s._cells)
        v = demo_view(ok=False)
        v.hops[2] = HopView("выход", "wg-NL-FREE-48", "WireGuard", True, note="свой сокет :1311 · On-Bridge")
        s.update_view(v)
        for k, widget in w0.items():
            self.assertIs(s.widgets[k], widget, k)
        self.assertEqual(s._cells, cells)
        self.assertTrue(all(c.winfo_exists() for c in cells))
        self.assertEqual(s.widgets["hop_title:2"].cget("text"), "wg-NL-FREE-48")
        self.assertEqual(s.widgets["hop_proto:2"].cget("text"), "WireGuard · свой сокет :1311 · On-Bridge")
        self.assertNotIn("hop_error:2", s.widgets)                     # the error went away
        self.assertEqual(s.widgets["hop:2"].cget("highlightbackground"), chain_strip.C["green"])
        self.assertTrue(s.widgets["hop_title:2"].winfo_manager())
        s.update_view(demo_view())                                     # the error is back, under the type
        err = s.widgets["hop_error:2"]
        self.assertEqual(err.cget("text"), "нет handshake")
        box = s.widgets["hop:2"]
        self.assertEqual([c for c in box.pack_slaves() if c.winfo_class() == "Label"][-1], err)
        v = demo_view()
        v.hops = v.hops[:2]
        s.update_view(v)                                               # 2 hops: rebuilt
        self.assertNotIn("hop:2", s.widgets)
        self.assertFalse(cells[0].winfo_exists())
        self.assertEqual(s.widgets["badge:1"].cget("bg"), chain_strip.C["peach"])   # the new exit

    def test_plus_changes_in_place(self):
        s = self.strip()
        left = s.widgets["plus_left"]
        s.update_view(demo_view(can_left=(True, "")))
        self.assertIs(s.widgets["plus_left"], left)
        self.assertTrue(left.allowed)
        self.assertNotEqual(left.bind("<Button-1>"), "")
        fire(left, "<Button-1>")
        self.assertEqual(self.calls, ["left"])
        s.update_view(demo_view(can_left=(False, "нельзя")))
        self.assertEqual(left.bind("<Button-1>"), "")
        self.assertEqual(s.tips["plus_left"].current_text(), "нельзя")

    def test_globes_are_canvases_and_a_click_checks(self):
        got = []
        s = self.strip(on_globe_click=got.append)
        for key in ("globe", "total_globe", "hop_globe:0", "hop_globe:2"):
            self.assertIsInstance(s.widgets[key], globe_check.GlobeCanvas, key)
        fire(s.widgets["hop_globe:1"].widget, "<Button-1>")
        fire(s.widgets["globe"].widget, "<Button-1>")
        fire(s.widgets["total_globe"].widget, "<Button-1>")
        self.assertEqual(got, [1, -1, -1])
        self.assertEqual(self.calls, [])                                # not a click on the box (replace)
        self.assertEqual(s.tips["hop_globe:1"].current_text(), "Щелчок - проверить сейчас")
        plain = self.strip()                                           # no handler: no click, no hand cursor
        self.assertEqual(plain.widgets["hop_globe:0"].widget.bind("<Button-1>"), "")

    def test_show_check(self):
        s = self.strip(on_globe_click=lambda i: None)
        w = s.widgets
        green, gray, red = chain_strip.C["green"], chain_strip.C["muted"], chain_strip.C["red"]
        s.show_check(1, "checking")
        self.assertTrue(w["hop_globe:1"].spinner.running)
        self.assertEqual(w["hop_globe:1"].cget("fg"), gray)
        s.update_view(demo_view())                                     # a state update keeps the wheel
        self.assertTrue(w["hop_globe:1"].spinner.running)
        s.show_check(1, "fail")
        self.assertFalse(w["hop_globe:1"].spinner.running)
        self.assertEqual(w["hop_globe:1"].cget("fg"), red)
        s.update_view(demo_view())                                     # red stays its 2 s
        self.assertEqual(w["hop_globe:1"].cget("fg"), red)
        s.show_check(1, "idle")
        self.assertEqual(w["hop_globe:1"].cget("fg"), gray)
        s.show_check(1, "ok")
        self.assertEqual(w["hop_globe:1"].cget("fg"), green)
        s.update_view(demo_view())                                     # the same automatic result: still green
        self.assertEqual(w["hop_globe:1"].cget("fg"), green)
        v = demo_view()
        v.hops[1].ok = None                                            # a newer automatic result wins
        s.update_view(v)
        self.assertEqual(w["hop_globe:1"].cget("fg"), gray)
        s.show_check(-1, "checking")                                   # the whole chain: both globes
        self.assertTrue(w["globe"].spinner.running and w["total_globe"].spinner.running)
        s.show_check(-1, "fail")
        self.assertEqual((w["globe"].cget("fg"), w["total_globe"].cget("fg")), (red, red))
        self.assertEqual(s.check_state(-1), "fail")
        s.show_check(-1, "bogus")                                      # unknown: ignored
        self.assertEqual(s.check_state(-1), "fail")

    def test_plus_off_with_the_reason(self):
        s = self.strip()
        left, right = s.widgets["plus_left"], s.widgets["plus_right"]
        self.assertFalse(left.allowed)
        self.assertTrue(right.allowed)
        self.assertIn("только первым звеном", s.tips["plus_left"].current_text())
        self.assertIn("справа", s.tips["plus_right"].current_text())
        self.assertEqual(left.bind("<Button-1>"), "")              # an off plus does nothing
        self.assertNotEqual(right.bind("<Button-1>"), "")
        self.assertEqual(left.cget("cursor"), "arrow")

    def test_hop_click_and_menu_handlers(self):
        s = self.strip()
        for w in (s.widgets["hop:1"], s.widgets["hop_title:1"], s.widgets["badge:1"]):
            fire(w, "<Button-1>")
            fire(w, "<Button-3>")
        self.assertEqual(self.calls, [("click", 1), ("menu", 1)] * 3)
        fire(s.widgets["plus_right"], "<Button-1>")
        self.assertEqual(self.calls[-1], "right")

    def test_nested_mini_line(self):
        nested = ("chain-1", "A", "FINLAND 5 → wg-NL-FREE-257")
        v = demo_view()
        v.hops[0] = HopView("bridge1", "wg-NL-FREE-257", "WireGuard", True, nested=nested)
        got = []
        s = self.strip(v, on_nested_click=got.append)
        mini = s.widgets["hop_nested:0"]
        self.assertEqual(mini.cget("text"), "⛓ A: FINLAND 5 → wg-NL-FREE-257")
        self.assertEqual(s.tips["hop_nested:0"].current_text(), "Цепочка внутри цепочки - открыть")
        self.assertLess(tkinter.font.Font(font=mini.cget("font")).actual("size"),
                        tkinter.font.Font(font=s.widgets["hop_title:0"].cget("font")).actual("size"))
        fire(mini, "<Button-1>")
        self.assertEqual(got, ["chain-1"])
        self.assertEqual(self.calls, [])                    # not a click on the box (replace)
        self.assertNotIn("hop_nested:1", s.widgets)
        self.strip(v, on_nested_click=None)                 # no handler: the click does nothing
        fire(self.strip(v).widgets["hop_nested:0"], "<Button-1>")


    def test_name_tooltip_and_rename_in_place(self):
        s = self.strip()
        self.assertIn("Служебный id: chain-3", s.tips["name"].current_text())
        self.assertNotEqual(s.widgets["name"].bind("<Double-Button-1>"), "")    # double click -> start_rename
        e = s.start_rename()
        self.assertIsNotNone(e)
        self.assertFalse(s.widgets["name"].winfo_manager())
        self.assertEqual(e.get(), "discord.wireguard")
        e.delete(0, tk.END)
        e.insert(0, "  дискорд   через WG ")
        s._end_rename(True)                                          # Enter
        self.assertEqual(self.calls, [("rename", "дискорд через WG")])
        self.assertTrue(s.widgets["name"].winfo_manager())
        e = s.start_rename()
        e.insert(0, "x")
        s._end_rename(False)                                         # Esc
        self.assertEqual(len(self.calls), 1)
        e = s.start_rename()
        e.delete(0, tk.END)
        s._end_rename(True)                                          # empty: nothing
        self.assertEqual(len(self.calls), 1)

    def test_rename_survives_a_state_update(self):
        s = self.strip()
        e = s.start_rename()
        s.update_view(demo_view(ok=False))
        self.assertIs(s.editor, e)

    def test_no_rename_without_handler(self):
        s = self.strip(on_rename=None)
        self.assertIsNone(s.start_rename())
        self.assertIn("Служебный id: chain-3", s.tips["name"].current_text())

    def test_compact_is_smaller(self):
        big = self.strip()
        small = self.strip(compact=True)
        size = lambda w: abs(int(tkinter.font.Font(root=self.root, font=w.cget("font")).actual("size")))
        self.assertLess(size(small.widgets["name"]), size(big.widgets["name"]))
        self.assertLess(size(small.widgets["hop_title:0"]), size(big.widgets["hop_title:0"]))
        width = lambda s: sum(c.winfo_reqwidth() for c in s._cells)
        self.assertLess(small.widgets["hop:0"].winfo_reqwidth(), big.widgets["hop:0"].winfo_reqwidth())
        self.assertLess(width(small), width(big))
        self.assertLess(small.winfo_reqheight(), big.winfo_reqheight())

    def test_narrow_wraps_the_boxes(self):
        s = self.strip()
        s._layout(1)
        rows = [int(s.widgets[f"hop:{i}"].master.master.grid_info()["row"]) for i in range(3)]
        self.assertEqual(rows, [0, 1, 2])
        self.assertEqual(int(s.plus_right.grid_info()["row"]), 2)
        s._layout(3)
        rows = [int(s.widgets[f"hop:{i}"].master.master.grid_info()["row"]) for i in range(3)]
        self.assertEqual(rows, [0, 0, 0])

    def test_configure_does_not_lay_out_inside_the_geometry_pass(self):
        # live 08.11.2026: update_idletasks inside the <Configure> binding left the exit box collapsed
        s = self.strip()
        s._relayout_job = None
        with mock.patch.object(s, "update_idletasks") as upd, mock.patch.object(s, "_layout") as lay:
            s._on_width(mock.Mock(width=300))
            s._on_width(mock.Mock(width=320))
            upd.assert_not_called()
            lay.assert_not_called()                                        # only scheduled, once
        self.assertIsNotNone(s._relayout_job)
        self.root.update_idletasks()                                       # the deferred re-layout runs
        self.assertIsNone(s._relayout_job)

    def test_hover_does_not_collapse_the_box(self):
        # live 08.11.2026: hovering the exit box squeezed it to its border (a frame width= option re-requested
        # width x 0 on every configure); it came back only when the box before it was hovered
        s = self.strip()
        self.root.update_idletasks()
        for i in range(3):
            box = s.widgets[f"hop:{i}"]
            full = box.winfo_reqheight()
            self.assertGreater(full, 20)
            for seq in ("<Enter>", "<Leave>", "<Enter>"):
                box.event_generate(seq)
                self.root.update_idletasks()
                self.assertEqual(box.winfo_reqheight(), full, (i, seq))
            box.configure(highlightbackground="#ff0000")             # any configure of the box
            self.root.update_idletasks()
            self.assertEqual(box.winfo_reqheight(), full)
        s.update_view(demo_view())                                   # _fill_cell configures the border too
        self.root.update_idletasks()
        self.assertEqual(s.collapsed(), [])
        self.assertGreaterEqual(s.widgets["hop:0"].winfo_reqwidth(), 190)   # the minimum width is kept

    def test_narrow_row_wraps_after_idle(self):
        s = self.strip()
        s._relayout_job = None
        s._cols = 0
        with mock.patch.object(s.hops_row, "winfo_width", return_value=50):
            s._schedule_relayout()
            self.root.update_idletasks()
        rows = [int(s.widgets[f"hop:{i}"].master.master.grid_info()["row"]) for i in range(3)]
        self.assertEqual(rows, [0, 1, 2])

    def test_empty_chain(self):
        s = self.strip(demo_view(hops=[], ok=None, ping_ms=None, ip="", at=""))
        self.assertIn("plus_left", s.widgets)
        self.assertNotIn("hop:0", s.widgets)


class ViewOfTest(unittest.TestCase):
    def setUp(self):
        chain_strip._KNOWN.clear()                    # the last known titles are per process

    def test_from_model_and_state(self):
        v = chain_strip.view_of(CHAIN, STATE, NODES, APPS)
        self.assertEqual(v.id, "chain-3")
        self.assertEqual([h.role for h in v.hops], ["bridge1", "выход"])
        self.assertEqual([h.title for h in v.hops], ["Discord · VLESS", "wg-NL-FREE-257"])
        self.assertEqual([h.proto for h in v.hops], ["VLESS", "WireGuard"])
        self.assertEqual(v.hops[0].note, "через :1262")
        self.assertEqual([h.ok for h in v.hops], [True, True])
        self.assertEqual((v.ok, v.ping_ms, v.ip, v.at, v.port, v.running), (True, 412, "185.184.195.70", "01:31",
                                                                            1903, True))
        self.assertFalse(v.can_left[0])                     # a group is hop 1: nothing can go before it
        self.assertIn("группа", v.can_left[1])
        self.assertTrue(v.can_right[0])
        self.assertEqual(chain_strip.view_of(CHAIN, STATE["chain-3"], NODES, APPS).ping_ms, 412)   # one record

    def test_not_checked_and_stopped(self):
        v = chain_strip.view_of(CHAIN, {}, NODES, APPS)
        self.assertIsNone(v.ok)
        self.assertEqual([h.ok for h in v.hops], [None, None])
        self.assertEqual(chain_strip.total_parts(v), ["не проверено"])
        st = {"chain-3": dict(STATE["chain-3"], running=False)}
        v = chain_strip.view_of(CHAIN, st, NODES, APPS)
        self.assertIsNone(v.ok)                              # stopped: gray, the last ping and IP stay
        self.assertEqual([h.ok for h in v.hops], [None, None])
        self.assertEqual(chain_strip.total_parts(v)[:2], ["остановлена", "412 мс"])

    def test_hop_problem_shown_in_the_box(self):
        chain = dict(CHAIN, hops=[{"kind": "proxy", "ref": "Proxy-1"}, {"kind": "proxy", "ref": "Proxy-7"}])
        v = chain_strip.view_of(chain, {}, NODES, APPS)
        self.assertIn("своём процессе", v.hops[1].error)
        self.assertEqual(v.hops[0].error, "")
        v = chain_strip.view_of(chain, {}, [], None)         # host down: no verdict, the last known title
        self.assertEqual([h.error for h in v.hops], ["", ""])
        self.assertEqual((v.hops[1].title, v.hops[1].proto, v.hops[1].ref), ("ovpn дом", "OpenVPN", "Proxy-7"))
        chain_strip._KNOWN.clear()
        v = chain_strip.view_of(chain, {}, [], None)         # never known: the ref
        self.assertEqual((v.hops[1].title, v.hops[1].proto), ("Proxy-7", ""))

    def test_left_plus_follows_the_first_hop(self):
        chain = dict(CHAIN, hops=[{"kind": "proxy", "ref": "Proxy-1"}, {"kind": "proxy", "ref": "Proxy-240"}])
        self.assertTrue(chain_strip.view_of(chain, {}, NODES, APPS).can_left[0])
        chain = dict(CHAIN, hops=[{"kind": "proxy", "ref": "Proxy-7"}, {"kind": "proxy", "ref": "Proxy-240"}])
        ok, why = chain_strip.view_of(chain, {}, NODES, APPS).can_left
        self.assertFalse(ok)
        self.assertTrue(why)

    def test_exit_node_note_and_nested(self):
        """Exit-node mode: the exit box of A says "свой сокет :<node port> · On-Bridge"; chain B whose bridge1 is that
        node shows the mini line of A."""
        riding = [dict(n, chain_bridge={"chain": "chain-3", "port": 2000, "name": "x"}) if n["sid"] == "Proxy-240"
                  else n for n in NODES]
        a = dict(CHAIN, exit_node=True, bridge_port=2000)
        b = {"id": "chain-4", "name": "B", "port": 1904,
             "hops": [{"kind": "proxy", "ref": "Proxy-240"}, {"kind": "proxy", "ref": "Proxy-1"}]}
        data = {"chains": [a, b]}
        va = chain_strip.view_of(a, STATE, riding, APPS, data=data)
        self.assertEqual(va.hops[1].note, "свой сокет :1340 · On-Bridge")
        self.assertIsNone(va.hops[1].nested)
        self.assertEqual(va.hops[1].error, "")              # its running node is not a conflict
        vb = chain_strip.view_of(b, {}, riding, APPS, data=data)
        self.assertEqual(vb.hops[0].nested, ("chain-3", "discord.wireguard", "Discord · VLESS → wg-NL-FREE-257"))
        self.assertEqual(vb.hops[0].error, "")
        self.assertIsNone(vb.hops[1].nested)
        c = dict(b, id="chain-5", hops=list(reversed(b["hops"])))   # the riding node as the exit of another chain
        self.assertIn("только bridge1", chain_strip.view_of(c, {}, riding, APPS, data=data).hops[1].error)
        free = chain_strip.view_of(dict(CHAIN), STATE, NODES, APPS)
        self.assertEqual(free.hops[1].note, "")
        self.assertIn("ключ WireGuard", free.hops[1].error)  # not the mode: the running node is a conflict


    def test_node_hop_in_the_middle_note(self):
        """Variant 2: the node hop in the middle says "свой сокет", the exit after it does not; no conflict text."""
        nodes = NODES + [{"sid": "Proxy-77", "port": 1377, "name": "us-socks-5", "running": True, "proto": "socks5"}]
        c = dict(CHAIN, hops=CHAIN["hops"] + [{"kind": "proxy", "ref": "Proxy-77"}], node_hop=1, exit_node=True,
                 bridge_port=2000)
        v = chain_strip.view_of(c, STATE, nodes, APPS)
        self.assertEqual([h.role for h in v.hops], ["bridge1", "bridge2", "выход"])
        self.assertEqual(v.hops[1].note, "свой сокет :1340 · On-Bridge")
        self.assertEqual(v.hops[1].error, "")
        self.assertEqual(v.hops[2].note, "")
        free = dict(c, node_hop=0, exit_node=False)                     # not in node mode: the busy key is a conflict
        self.assertIn("выбивать", chain_strip.view_of(free, STATE, nodes, APPS).hops[1].error)

    def test_exit_node_box_keeps_its_name_while_the_node_restarts(self):
        """Bug 08.11.2026: the exit box blinked empty while its node restarted (NODE_LIST without it / not yet)."""
        a = dict(CHAIN, exit_node=True, bridge_port=2000)
        before = chain_strip.view_of(a, STATE, NODES, APPS)
        self.assertEqual((before.hops[1].title, before.hops[1].proto, before.hops[1].note),
                         ("wg-NL-FREE-257", "WireGuard", "свой сокет :1340 · On-Bridge"))
        gone = [n for n in NODES if n["sid"] != "Proxy-240"]
        for nodes in (gone, []):
            v = chain_strip.view_of(a, STATE, nodes, APPS)
            self.assertEqual((v.hops[1].title, v.hops[1].proto, v.hops[1].note),
                             ("wg-NL-FREE-257", "WireGuard", "свой сокет :1340 · On-Bridge"))

    def test_roles_come_from_the_model(self):
        self.assertEqual([chains_model.role(i, 3) for i in range(3)], ["bridge1", "bridge2", "выход"])


class OnBridgeViewTest(unittest.TestCase):
    """On-Bridge via chains (stage 2): the view of a service chain."""

    def setUp(self):
        import settings_manager
        settings_manager.set_setting("language", "ru")       # the notes are checked in Russian (alone: "en")
        chain_strip._KNOWN.clear()

    def test_service_chain_view(self):
        nodes = [dict(n, bridge=n["sid"] == "Proxy-1") for n in NODES] + [
            {"sid": "Proxy-9", "port": 1309, "name": "мост 2", "running": True, "proto": "vless", "bridge": True}]
        data = chains_model.empty()
        chain = chains_model.make_onbridge_chain(data, "Proxy-240", nodes)
        chain["hops"][0]["pool"] = ["Proxy-1"]                      # the stored pool is older: the view counts NODE_LIST
        v = chain_strip.view_of(chain, {}, nodes, APPS, data=data)
        self.assertEqual([h.title for h in v.hops], ["Финляндия", "wg-NL-FREE-257"])
        self.assertIn("🔄 авто из 2", v.hops[0].note)
        self.assertIn("свой сокет :1340", v.hops[1].note)
        self.assertEqual([h.error for h in v.hops], ["", ""])
        self.assertEqual(v.can_left, (False, "служебная цепочка On-Bridge: меняется из Обзора"))
        self.assertEqual(v.can_right, (False, "служебная цепочка On-Bridge: меняется из Обзора"))


class ViewDictTest(unittest.TestCase):
    """view_to_dict / view_from_dict: the view of a card over IPC (VIEW / VIEWS of the mod "chains")."""

    def roundtrip(self, v: ChainView) -> ChainView:
        import json
        text = json.dumps(chain_strip.view_to_dict(v), ensure_ascii=False)
        self.assertNotIn("\n", text)
        return chain_strip.view_from_dict(json.loads(text))

    def test_roundtrip_demo_view(self):
        v = demo_view()
        v.hops[0].nested = ("chain-1", "inner", "A → B")
        v.hops[1].lock, v.hops[1].ref, v.hops[1].hop_id = "user", "Proxy-1", "hop-2"
        v.hops[2].lock, v.hops[2].lock_why = "fixed", "звено-узел"
        self.assertEqual(self.roundtrip(v), v)

    def test_roundtrip_view_of(self):
        for state in (STATE, None, {"chain-3": {"running": False, "at": "2026-11-08T01:31:22", "ok": True}}):
            v = chain_strip.view_of(CHAIN, state, NODES, APPS)
            self.assertEqual(self.roundtrip(v), v)

    def test_roundtrip_onbridge(self):
        nodes = [dict(n, bridge=n["sid"] == "Proxy-1") for n in NODES]
        data = chains_model.empty()
        chain = chains_model.make_onbridge_chain(data, "Proxy-240", nodes)
        v = chain_strip.view_of(chain, {}, nodes, APPS, data=data)
        self.assertFalse(v.can_right[0])
        self.assertEqual(self.roundtrip(v), v)

    def test_dict_is_plain_json(self):
        d = chain_strip.view_to_dict(demo_view())
        self.assertEqual(d["can_left"], [False, "Discord · VLESS - группа приложения: она может быть только первым "
                                                "звеном"])
        self.assertEqual(d["can_right"], [True, ""])
        self.assertEqual([h["role"] for h in d["hops"]], ["bridge1", "bridge2", "выход"])
        self.assertIsNone(d["hops"][0]["nested"])
        self.assertEqual(set(d["hops"][0]), set(chain_strip._HOP_KEYS))

    def test_from_dict_rejects_junk(self):
        for junk in (None, [], "chain-3", 3, {}, {"id": ""}, {"id": None}, {"name": "x"}):
            self.assertIsNone(chain_strip.view_from_dict(junk), junk)

    def test_from_dict_is_tolerant(self):
        v = chain_strip.view_from_dict({"id": "chain-9", "extra": 1, "ok": "yes", "ping_ms": "12x", "port": "1904",
                                        "can_left": "no", "can_right": [0], "running": 1,
                                        "hops": [None, 5, "x", {"role": "bridge1", "ok": 1, "lock": "admin",
                                                                "nested": "chain-1"},
                                                 {"title": "Финляндия", "ok": False, "lock": "fixed",
                                                  "nested": ["chain-1", "inner", "A → B"]},
                                                 {"lock": "user", "nested": []}]})
        self.assertEqual(v.id, "chain-9")
        self.assertEqual(v.name, "chain-9")                       # no name - the id, as view_of
        self.assertIsNone(v.ok)
        self.assertIsNone(v.ping_ms)
        self.assertEqual(v.port, 1904)
        self.assertEqual(v.can_left, (True, ""))
        self.assertEqual(v.can_right, (False, ""))
        self.assertTrue(v.running)
        self.assertEqual(len(v.hops), 3)                           # not dicts skipped
        h0, h1, h2 = v.hops
        self.assertIsNone(h0.ok)
        self.assertEqual(h0.lock, "")                              # not "user" / "fixed"
        self.assertIsNone(h0.nested)                               # a string is not a nested tuple
        self.assertEqual((h1.title, h1.ok, h1.lock), ("Финляндия", False, "fixed"))
        self.assertEqual(h1.nested, ("chain-1", "inner", "A → B"))
        self.assertEqual((h2.lock, h2.nested, h2.role, h2.title), ("user", None, "", ""))
        self.assertEqual(chain_strip.view_from_dict({"id": "chain-9", "hops": "nope"}).hops, [])
        self.assertEqual(chain_strip.view_from_dict({"id": "chain-9", "hops": None}).hops, [])

    def test_strip_draws_a_view_from_dict(self):
        """The mod "apps" draws the picture it got: the same as the card of the mod "chains"."""
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        a = ChainStrip(root, demo_view())
        b = ChainStrip(root, chain_strip.view_from_dict(chain_strip.view_to_dict(demo_view())))
        for key in ("name", "hop_title:0", "hop_title:2", "hop_proto:0"):
            self.assertEqual(a.widgets[key].cget("text"), b.widgets[key].cget("text"), key)


class SocketAndCopyViewTest(unittest.TestCase):
    """09.11.2026: a hop via the node's own socket ("через сокет :<port>") and a copy of a chain ("⧉ копия ...")."""

    def setUp(self):
        import settings_manager
        settings_manager.set_setting("language", "ru")
        chain_strip._KNOWN.clear()

    def chains(self):
        d = chains_model.empty()
        src = chains_model.new_chain(d, hops=[chains_model.hop("proxy", "Proxy-1"),
                                              chains_model.hop("proxy", "Proxy-240")], name="Финка WG")
        clone = chains_model.clone_chain(d, src["id"], NODES)
        chains_model.set_hop_socket(clone, 1, True)
        return d, src, clone

    def test_socket_note_with_the_port_of_the_running_node(self):
        d, _src, clone = self.chains()
        v = chain_strip.view_of(clone, {}, NODES, APPS, data=d)
        self.assertEqual(v.hops[1].note, "через сокет :1340")
        stopped = [dict(n, running=False) if n["sid"] == "Proxy-240" else n for n in NODES]
        v = chain_strip.view_of(clone, {}, stopped, APPS, data=d)
        self.assertEqual(v.hops[1].note, "через сокет · узел не запущен")
        v = chain_strip.view_of(clone, {}, [], APPS, data=d)            # no NODE_LIST: no verdict
        self.assertEqual(v.hops[1].note, "через сокет")
        chains_model.set_hop_auto(clone, 1, True, ["Proxy-7"])
        v = chain_strip.view_of(clone, {}, NODES, APPS, data=d)
        self.assertEqual(v.hops[1].note, "через сокет :1340 · 🔄 авто из 2")
        self.assertEqual(chain_strip.view_of(clone, {}, NODES, APPS, data=d).hops[0].note, "")

    def test_copy_names_its_original(self):
        d, src, clone = self.chains()
        v = chain_strip.view_of(clone, {}, NODES, APPS, data=d)
        self.assertEqual(v.clone_of, "Финка WG")
        self.assertEqual(chain_strip.view_of(src, {}, NODES, APPS, data=d).clone_of, "")
        chains_model.remove_chain(d, src["id"])                          # the original is gone: no line
        self.assertEqual(chain_strip.view_of(clone, {}, NODES, APPS, data=d).clone_of, "")
        self.assertEqual(chain_strip.view_of(clone, {}, NODES, APPS).clone_of, "")     # no data
        self.assertEqual(chain_strip.view_from_dict(chain_strip.view_to_dict(v)).clone_of, "Финка WG")
        self.assertEqual(chain_strip.view_from_dict({"id": "chain-9"}).clone_of, "")

    def test_strip_head_shows_the_copy(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        d, src, clone = self.chains()
        s = ChainStrip(root, chain_strip.view_of(clone, {}, NODES, APPS, data=d), on_rename=lambda n: None)
        self.assertEqual(s.widgets["clone"].cget("text"), "⧉ копия Финка WG")
        self.assertEqual(s.widgets["clone"].winfo_manager(), "pack")
        self.assertEqual(s.tips["name"].current_text(),
                         f"Служебный id: {clone['id']}\nКопия цепочки Финка WG\nДвойной щелчок - переименовать")
        self.assertIn("через сокет :1340", s.widgets["hop_proto:1"].cget("text"))
        s.update_view(chain_strip.view_of(src, {}, NODES, APPS, data=d))
        self.assertEqual(s.widgets["clone"].winfo_manager(), "")
        self.assertEqual(s.tips["name"].current_text(), f"Служебный id: {src['id']}\nДвойной щелчок - переименовать")


class FastReserveFavViewTest(unittest.TestCase):
    """Fastest favorites with reserved exits (09.11.2026): HopView cands / fast / reserve / fav, the notes, the
    tooltip of a hop with the Watcher measures, the IPC dict and old dicts without these keys."""

    NODES = NODES + [{"sid": "Proxy-2", "port": 1263, "name": "Германия", "running": True, "proto": "vless"},
                     {"sid": "Proxy-241", "port": 1341, "name": "wg-DE-2", "running": False, "proto": "wireguard"},
                     {"sid": "Proxy-250", "port": 1350, "name": "awg-SE", "running": False, "proto": "amneziawg"}]

    def setUp(self):
        import settings_manager
        settings_manager.set_setting("language", "ru")
        chain_strip._KNOWN.clear()

    def chain(self):
        d = chains_model.empty()
        c = chains_model.new_chain(d, hops=[chains_model.hop("proxy", "Proxy-1"),
                                            chains_model.hop("proxy", "Proxy-240")], name="Discord быстрый")
        fav = chains_model.new_set(d, "Discord", "vless", ["Proxy-1", "Proxy-2"])
        chains_model.bind_set(d, c, 0, fav["id"], self.NODES)
        chains_model.set_hop_fast(c, 0, True)
        chains_model.set_hop_reserve(c, 1, True, self.NODES)
        c["hops"][1]["pool"] = ["Proxy-240", "Proxy-241", "Proxy-250"]
        return d, c

    def state(self, c, **kw):
        st = {"ok": True, "hops": [True, True], "running": True, "at": "2026-11-09T10:00:00",
              "cands": {"0": [{"sid": "Proxy-1", "ok": True, "ms": 120}, {"sid": "Proxy-2", "ok": False, "ms": None},
                              "junk", {"ok": True}],
                        "1": [{"sid": "Proxy-240", "ok": True, "ms": 300}, {"sid": "Proxy-250", "ok": True, "ms": 250}]},
              "reserved": ["Proxy-240", "Proxy-250"]}
        st.update(kw)
        return {c["id"]: st}

    def test_fields_of_view_of(self):
        d, c = self.chain()
        v = chain_strip.view_of(c, self.state(c), self.NODES, APPS, data=d)
        h0, h1 = v.hops
        self.assertEqual((h0.fast, h0.reserve, h0.fav, h0.fav_n), (True, False, "Discord", 2))
        self.assertEqual(h0.cands, [{"sid": "Proxy-1", "name": "Финляндия", "ok": True, "ms": 120},
                                    {"sid": "Proxy-2", "name": "Германия", "ok": False, "ms": None}])
        self.assertEqual((h1.fast, h1.reserve, h1.fav, h1.reserve_n, h1.reserve_ok), (False, True, "", 3, 2))
        self.assertEqual([x["name"] for x in h1.cands], ["wg-NL-FREE-257", "awg-SE"])
        self.assertEqual(chain_strip.cand_ms(h0), 120)
        self.assertIsNone(chain_strip.cand_ms(HopView("x", "", "", None, ref="Proxy-2", cands=h0.cands)))

    def test_notes(self):
        d, c = self.chain()
        v = chain_strip.view_of(c, self.state(c), self.NODES, APPS, data=d)
        self.assertEqual(v.hops[0].note, "⭐ Discord · 2 · ⚡ быстрейший · 120 мс")
        self.assertEqual(v.hops[1].note, "🔄 авто из 3 · 🛡 резерв 3 (подтверждено 2)")
        v = chain_strip.view_of(c, {}, self.NODES, APPS, data=d)              # not measured / not reserved yet
        self.assertEqual(v.hops[0].note, "⭐ Discord · 2 · ⚡ быстрейший")
        self.assertEqual(v.hops[1].note, "🔄 авто из 3 · 🛡 резерв 3 (подтверждено 0)")
        self.assertEqual(v.hops[0].cands, [])
        self.assertNotIn("набор", v.hops[0].note)

    def test_builtin_favorites_and_locked_hop(self):
        d, c = self.chain()
        chains_model.bind_set(d, c, 0, "all:vless", self.NODES)
        v = chain_strip.view_of(c, self.state(c), self.NODES, APPS, data=d)
        self.assertEqual(v.hops[0].fav, "Все VLESS")
        self.assertTrue(v.hops[0].note.startswith("⭐ Все VLESS · "), v.hops[0].note)
        c["hops"][0]["lock"] = True                       # 🔒: no auto-pick, so no fastest; the reserve holds one
        c["hops"][1]["lock"] = True
        v = chain_strip.view_of(c, self.state(c), self.NODES, APPS, data=d)
        self.assertFalse(v.hops[0].fast)
        self.assertNotIn("⚡", v.hops[0].note)
        self.assertEqual(v.hops[1].note, "🛡 резерв 1 (подтверждено 1)")

    def test_compact_note_and_strip(self):
        d, c = self.chain()
        d["sets"][0]["name"] = "Discord самые быстрые"
        v = chain_strip.view_of(c, self.state(c), self.NODES, APPS, data=d)
        self.assertEqual(chain_strip.compact_note(v.hops[0]), "⭐ Discord сам… · ⚡ 120 мс")
        self.assertEqual(chain_strip.compact_note(v.hops[1]), "🔄 авто из 3 · 🛡 2/3")
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        big, small = ChainStrip(root, v), ChainStrip(root, v, compact=True)
        self.assertEqual(big.widgets["hop_proto:1"].cget("text"),
                         "WireGuard · 🔄 авто из 3 · 🛡 резерв 3 (подтверждено 2)")
        self.assertEqual(small.widgets["hop_proto:1"].cget("text"), "WireGuard · 🔄 авто из 3 · 🛡 2/3")
        self.assertEqual(small.widgets["hop_proto:0"].cget("text"), "VLESS · ⭐ Discord сам… · ⚡ 120 мс")

    def test_tooltip_lists_the_candidates(self):
        d, c = self.chain()
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        s = ChainStrip(root, chain_strip.view_of(c, self.state(c), self.NODES, APPS, data=d))
        self.assertEqual(s.tips["hop:0"].current_text(),
                         "Кандидаты (замер):\n▶ Финляндия · ок · 120 мс\n◦ Германия · нет\n"
                         "Щелчок - заменить, правая кнопка - меню")
        self.assertIn("◦ awg-SE · ок · 250 мс", s.tips["hop:1"].current_text())
        self.assertIn("▶ wg-NL-FREE-257 · ок · 300 мс", s.tips["hop:1"].current_text())
        s.update_view(chain_strip.view_of(c, {}, self.NODES, APPS, data=d))
        self.assertEqual(s.tips["hop:0"].current_text(), "Щелчок - заменить, правая кнопка - меню")

    def test_roundtrip(self):
        import json
        d, c = self.chain()
        v = chain_strip.view_of(c, self.state(c), self.NODES, APPS, data=d)
        back = chain_strip.view_from_dict(json.loads(json.dumps(chain_strip.view_to_dict(v), ensure_ascii=False)))
        self.assertEqual(back, v)
        self.assertEqual(chain_strip.compact_note(back.hops[0]), chain_strip.compact_note(v.hops[0]))

    def test_old_dict_without_the_new_keys(self):
        """A view of an older mod "chains": no cands / fast / reserve / fav - read, the note drawn as it came."""
        old = {"id": "chain-3", "name": "x", "hops": [{"role": "bridge1", "title": "Финляндия", "proto": "VLESS",
                                                       "ok": True, "note": "🔄 набор \"Мои\" · 2", "ref": "Proxy-1"}]}
        v = chain_strip.view_from_dict(old)
        h = v.hops[0]
        self.assertEqual((h.cands, h.fast, h.reserve, h.fav, h.fav_n, h.reserve_n, h.reserve_ok),
                         ([], False, False, "", 0, 0, 0))
        self.assertEqual(h.fav_ids, [])                                 # several favorites (09.11.2026)
        self.assertEqual(chain_strip.compact_note(h), "🔄 набор \"Мои\" · 2")
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        s = ChainStrip(root, v, compact=True)
        self.assertEqual(s.widgets["hop_proto:0"].cget("text"), "VLESS · 🔄 набор \"Мои\" · 2")

    def test_from_dict_tolerates_junk_in_the_new_keys(self):
        v = chain_strip.view_from_dict({"id": "chain-9", "hops": [
            {"cands": [None, {"sid": ""}, {"sid": "Proxy-1", "name": "Ф", "ok": 1, "ms": True},
                       {"sid": "Proxy-2", "ms": "77"}],
             "fast": "yes", "reserve": 1, "fav": None, "fav_n": True, "reserve_n": "3", "reserve_ok": "x"}]})
        h = v.hops[0]
        self.assertEqual(h.cands, [{"sid": "Proxy-1", "name": "Ф", "ok": None, "ms": None},
                                   {"sid": "Proxy-2", "name": "Proxy-2", "ok": None, "ms": 77}])
        self.assertEqual((h.fast, h.reserve, h.fav, h.fav_n, h.reserve_n, h.reserve_ok),
                         (False, False, "", 0, 3, 0))


if __name__ == "__main__":
    unittest.main()
