"""Clipboard shortcuts and right-click menu for tk.Entry fields.

Shared by gui.py and overview_view.py (the inline editors on overview cards),
so it must not import either of them.
"""

from __future__ import annotations

import tkinter as tk
from typing import Optional

from i18n import t


def clipboard_text(widget: tk.Misc) -> str:
    """The clipboard as text (tk.TclError when there is none). Use this, not widget.clipboard_get(): while this very
    process owns the clipboard, `clipboard get` of Tk 8.6 decodes it in 4000-byte portions (ClipboardGetProc in
    tkClipboard.c), so a non-ASCII letter cut by a portion border turns into two Latin-1 ones. `selection get` joins
    the bytes first; text owned by another program comes the same way through both."""
    return widget.selection_get(selection="CLIPBOARD")


def attach_clipboard_and_context_menu(widget: tk.Entry, palette: Optional[dict[str, str]] = None) -> None:
    """Enable Ctrl+V/C/X/A (EN/RU layout) and a right-click Paste/Copy/Cut menu.

    While the menu is open `widget.menu_active` is True, so a FocusOut handler
    (inline editors save on blur) can tell the menu from a real click-away.
    """
    colors = {}
    if palette:
        colors = dict(bg=palette["overlay"], fg=palette["text"],
                      activebackground=palette["hover"], activeforeground=palette["text"])
    menu = tk.Menu(widget, tearoff=0, font=("Segoe UI", 9), **colors)
    widget.menu_active = False

    def do_cut():
        try:
            widget.event_generate("<<Cut>>")
        except Exception:
            pass

    def do_copy():
        try:
            widget.event_generate("<<Copy>>")
        except Exception:
            pass

    def do_paste():
        try:
            text = clipboard_text(widget)
            if text:
                try:
                    widget.delete(tk.SEL_FIRST, tk.SEL_LAST)
                except tk.TclError:
                    pass
                widget.insert(tk.INSERT, text)
        except Exception:
            pass

    def do_select_all():
        widget.select_range(0, tk.END)
        widget.icursor(tk.END)

    def do_clear():
        widget.delete(0, tk.END)

    menu.add_command(label=t("ctx_paste"), command=do_paste)
    menu.add_command(label=t("ctx_copy"), command=do_copy)
    menu.add_command(label=t("ctx_cut"), command=do_cut)
    menu.add_separator()
    menu.add_command(label=t("ctx_select_all"), command=do_select_all)
    menu.add_command(label=t("ctx_clear"), command=do_clear)

    def menu_closed():
        widget.menu_active = False

    def show_popup(event):
        widget.menu_active = True
        widget.focus_set()
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
            try:
                widget.focus_set()
                # the FocusOut queued by the menu may arrive after tk_popup returns
                widget.after(200, menu_closed)
            except tk.TclError:
                pass
        return "break"

    widget.bind("<Button-3>", show_popup)

    for seq in ("<Control-v>", "<Control-V>", "<Control-KeyPress-v>", "<Control-KeyPress-V>"):
        widget.bind(seq, lambda e: (do_paste(), "break")[1])
    for seq in ("<Control-c>", "<Control-C>", "<Control-KeyPress-c>", "<Control-KeyPress-C>"):
        widget.bind(seq, lambda e: (do_copy(), "break")[1])
    for seq in ("<Control-x>", "<Control-X>", "<Control-KeyPress-x>", "<Control-KeyPress-X>"):
        widget.bind(seq, lambda e: (do_cut(), "break")[1])
    for seq in ("<Control-a>", "<Control-A>", "<Control-KeyPress-a>", "<Control-KeyPress-A>"):
        widget.bind(seq, lambda e: (do_select_all(), "break")[1])

    # Windows Russian layout support (Keycodes 86=V, 67=C, 88=X, 65=A)
    def on_key(event):
        if event.state & 4:
            if event.keycode == 86 or event.keysym in ("Cyrillic_em", "Cyrillic_EM"):
                do_paste()
                return "break"
            elif event.keycode == 67 or event.keysym in ("Cyrillic_es", "Cyrillic_ES"):
                do_copy()
                return "break"
            elif event.keycode == 88 or event.keysym in ("Cyrillic_che", "Cyrillic_CHE"):
                do_cut()
                return "break"
            elif event.keycode == 65 or event.keysym in ("Cyrillic_ef", "Cyrillic_EF"):
                do_select_all()
                return "break"

    widget.bind("<KeyPress>", on_key, add="+")
