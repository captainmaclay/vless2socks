"""On-Bridge via chains (stage 2, build/onbridge_chains_brief.md): the host's modal windows.

- `OnBridgeDialog` - "🌉 Настройка bridge…" of a node that has its service chain "On-Bridge · <node>": the bridges
  of the group 🌉 Bridge with a tick each (unticked -> `pool_exclude` of hop 1), the preferred bridge (`pref`,
  radio; "Авто" - the live bridge with the lowest ping), "Расширенно…" (the host opens the mod chains with
  FOCUS <chain id>). Save -> `on_save(pref, exclude)` (the host calls `chains_model.set_onbridge_pool`).
  Favorites bridges (10.11.2026): the source of the bridges - "🌉 группы Bridge" / "⭐ наборов избранного" (radio)
  and the favorites sets with a tick each; a change is applied at once through `on_source(source, set_ids) -> error`
  (the host calls `chains_model.set_onbridge_source`) and the window is opened anew (`on_reopen`); "Удалить
  текущий мост" -> `on_drop() -> error` (`chains_model.drop_current_bridge`).
- `MigrateDialog` - "Перенести On-Bridge на цепочки…": the list from `onbridge_migrate.plan`, then
  `on_confirm()` (the host makes the backup, migrates, saves instances.json and settings "chains").

Pure Tk; no gui / mods import (the host passes the data, the palette and the callbacks). Texts via i18n.
"""

from __future__ import annotations

import tkinter as tk
from typing import Any, Callable, Optional

from i18n import t

#: state of a bridge -> (mark, palette key)
_MARKS = {"up": ("●", "green"), "starting": ("●", "yellow")}


def _center_over(win: tk.Toplevel, parent: tk.Misc) -> None:
    try:
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 3
        win.geometry(f"+{max(0, x)}+{max(0, y)}")
    except Exception:
        pass


def _px(win: tk.Misc, n: int) -> int:
    """Design pixels (96 dpi) -> screen pixels: wrap widths follow the screen scaling (125-200% on laptops)."""
    try:
        return int(n * win.winfo_fpixels("1i") / 96.0)
    except tk.TclError:
        return n


def _show_modal(win: tk.Toplevel, master: tk.Misc, show: bool) -> None:
    if show:
        _center_over(win, master)
        try:
            win.grab_set()
        except tk.TclError:
            pass
    else:
        win.withdraw()


class OnBridgeDialog(tk.Toplevel):
    """Bridge setup of a node's service chain.

    `bridges`: [{"sid", "name", "port", "state": "up"|"starting"|"down", "ip": ""}] - the group 🌉 Bridge without
    the node itself, in NODE_LIST order. `chain`: the service chain (hop 1 has "ref", "pref", "pool_exclude")."""

    AUTO = ""

    def __init__(self, master: tk.Misc, node_name: str, node_port: Any, chain: dict, bridges: list,
                 on_save: Callable[[str, list], Any], on_advanced: Optional[Callable[[], Any]] = None,
                 colors: Optional[dict] = None, family: str = "Segoe UI", show: bool = True,
                 sets: Optional[list] = None, on_source: Optional[Callable[[str, list], str]] = None,
                 on_reopen: Optional[Callable[[], Any]] = None, on_drop: Optional[Callable[[], str]] = None):
        super().__init__(master)
        C = self.C = dict(colors or {})
        for key, value in (("bg", "#1e1e2e"), ("card", "#313244"), ("text", "#cdd6f4"), ("subtext", "#a6adc8"),
                           ("muted", "#6c7086"), ("overlay", "#45475a"), ("blue", "#89b4fa"), ("green", "#a6e3a1"),
                           ("yellow", "#f9e2af"), ("red", "#f38ba8")):
            C.setdefault(key, value)
        self.on_save, self.on_advanced = on_save, on_advanced
        self.on_source, self.on_reopen, self.on_drop = on_source, on_reopen, on_drop
        self.chain = chain or {}
        hop1 = (self.chain.get("hops") or [{}])[0] or {}
        self.source = "sets" if hop1.get("bridge_src") == "sets" else "group"   # no set left: no bridge (15.8 B)
        self.sets = [x for x in (sets or []) if isinstance(x, dict) and x.get("id")]
        self.bridges = [b for b in (bridges or []) if b.get("sid")]
        sids = [b["sid"] for b in self.bridges]
        excluded = {str(s) for s in (hop1.get("pool_exclude") or [])}
        pref = str(hop1.get("pref") or "")
        now = str(hop1.get("ref") or "")
        bg = C["bg"]
        self.title(t("onbridge_title", name=node_name))
        self.configure(bg=bg)
        self.resizable(False, False)
        self.transient(master)

        tk.Label(self, text=t("onbridge_head", name=node_name, port=node_port,
                              chain=self.chain.get("name") or self.chain.get("id", "")),
                 font=(family, 10, "bold"), fg=C["text"], bg=bg).pack(anchor="w", padx=12, pady=(10, 2))
        now_b = next((b for b in self.bridges if b["sid"] == now), None)
        now_text = (t("onbridge_now", bridge=f"{now_b['name']} :{now_b['port']}") if now_b is not None
                    else t("onbridge_now", bridge=now) if now else t("onbridge_now_none"))
        self.now_label = tk.Label(self, text=now_text, font=(family, 9), fg=C["subtext"], bg=bg)
        self.now_label.pack(anchor="w", padx=12, pady=(0, 8))
        self._source_block(family)

        self.pref_var = tk.StringVar(master=self, value=pref if pref in sids else self.AUTO)
        self.pool_vars: dict = {}
        self.checks: dict = {}
        self.radios: dict = {}
        box = tk.Frame(self, bg=C["card"])
        box.pack(fill=tk.X, padx=12)
        head = tk.Frame(box, bg=C["card"])
        head.pack(fill=tk.X, padx=6, pady=(4, 0))
        tk.Label(head, text=t("onbridge_col_pool"), font=(family, 8), fg=C["subtext"], bg=C["card"],
                 width=7, anchor="w").pack(side=tk.LEFT)
        tk.Label(head, text=t("onbridge_col_pref"), font=(family, 8), fg=C["subtext"], bg=C["card"],
                 anchor="w").pack(side=tk.LEFT)
        auto_row = tk.Frame(box, bg=C["card"])
        auto_row.pack(fill=tk.X, padx=6, pady=1)
        tk.Label(auto_row, text="", width=7, bg=C["card"]).pack(side=tk.LEFT)
        self.radios[self.AUTO] = self._radio(auto_row, self.AUTO, t("onbridge_auto"), family)
        for b in self.bridges:
            row = tk.Frame(box, bg=C["card"])
            row.pack(fill=tk.X, padx=6, pady=1)
            var = tk.BooleanVar(master=self, value=b["sid"] not in excluded)
            self.pool_vars[b["sid"]] = var
            chk = tk.Checkbutton(row, variable=var, bg=C["card"], selectcolor=C["overlay"],
                                 activebackground=C["card"], width=4, anchor="w",
                                 command=lambda s=b["sid"]: self._on_pool(s))
            chk.pack(side=tk.LEFT)
            self.checks[b["sid"]] = chk
            mark, color = _MARKS.get(b.get("state"), ("●", "red"))
            tk.Label(row, text=mark, fg=C[color], bg=C["card"], font=(family, 9)).pack(side=tk.LEFT)
            label = f"{b.get('name') or b['sid']} :{b.get('port', '')}"
            if b.get("ip"):
                label += f" · {b['ip']}"
            if b["sid"] == now:
                label += f" · {t('onbridge_now_mark')}"
            self.radios[b["sid"]] = self._radio(row, b["sid"], label, family)
        if not self.bridges:
            tk.Label(box, text=t("onbridge_none_sets" if self.source == "sets" else "onbridge_none"), font=(family, 9), fg=C["muted"], bg=C["card"],
                     justify=tk.LEFT, wraplength=_px(self, 420)).pack(anchor="w", padx=10, pady=6)
        self.pref_var.trace_add("write", lambda *_: self._on_pref())

        self.warn_label = tk.Label(self, text="", font=(family, 8), fg=C["yellow"], bg=bg)
        self.warn_label.pack(anchor="w", padx=12, pady=(4, 0))
        tk.Label(self, text=t("onbridge_hint"), font=(family, 8), fg=C["subtext"], bg=bg, justify=tk.LEFT,
                 wraplength=_px(self, 440)).pack(anchor="w", padx=12, pady=(2, 8))

        bar = tk.Frame(self, bg=bg)
        bar.pack(fill=tk.X, padx=12, pady=(0, 10))
        self.btn_advanced = tk.Button(bar, text=t("onbridge_btn_advanced"), font=(family, 9), bg=C["overlay"],
                                      fg=C["text"], relief=tk.FLAT, padx=10, pady=3, command=self.advanced,
                                      state=tk.NORMAL if on_advanced is not None else tk.DISABLED)
        self.btn_advanced.pack(side=tk.LEFT)
        pool = [b for b in self.bridges if b["sid"] not in excluded]
        can_drop = on_drop is not None and bool(now) and len(pool) > 1
        self.btn_drop = tk.Button(bar, text=t("onbridge_btn_drop") if can_drop or on_drop is None or not now
                                  else f"{t('onbridge_btn_drop')} - {t('onbridge_drop_last')}",
                                  font=(family, 9), bg=C["overlay"], fg=C["text"], relief=tk.FLAT, padx=10, pady=3,
                                  command=self.drop, state=tk.NORMAL if can_drop else tk.DISABLED)
        self.btn_drop.pack(side=tk.LEFT, padx=(6, 0))
        tk.Button(bar, text=t("btn_cancel"), font=(family, 9), bg=C["overlay"], fg=C["text"], relief=tk.FLAT,
                  padx=12, pady=3, command=self.destroy).pack(side=tk.RIGHT)
        self.btn_save = tk.Button(bar, text=t("bridge_btn_save"), font=(family, 9, "bold"), bg=C["blue"],
                                  fg=C["bg"], relief=tk.FLAT, padx=12, pady=3, command=self.save)
        self.btn_save.pack(side=tk.RIGHT, padx=(0, 6))
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self.save())
        self._sync()
        _show_modal(self, master, show)

    def _source_block(self, family: str) -> None:
        """The source of the bridges (radio) and the favorites sets with a tick each (10.11.2026)."""
        C, bg = self.C, self.C["bg"]
        on = tk.NORMAL if self.on_source is not None else tk.DISABLED
        row = tk.Frame(self, bg=bg)
        row.pack(fill=tk.X, padx=12, pady=(0, 4))
        tk.Label(row, text=t("onbridge_src_title"), font=(family, 9, "bold"), fg=C["text"], bg=bg).pack(side=tk.LEFT)
        self.src_var = tk.StringVar(master=self, value=self.source)
        self.src_radios = {}
        for value, key in (("group", "onbridge_src_group"), ("sets", "onbridge_src_sets")):
            rb = tk.Radiobutton(row, text=t(key), value=value, variable=self.src_var, font=(family, 9),
                                fg=C["text"], bg=bg, selectcolor=C["overlay"], activebackground=bg,
                                activeforeground=C["text"], state=on, command=self._on_source)
            rb.pack(side=tk.LEFT, padx=(6, 0))
            self.src_radios[value] = rb
        self.set_vars: dict = {}
        self.set_checks: dict = {}
        if not self.sets:
            tk.Label(self, text=t("onbridge_sets_none"), font=(family, 8), fg=C["muted"], bg=bg).pack(
                anchor="w", padx=12, pady=(0, 6))
            return
        tk.Label(self, text=t("onbridge_sets_title"), font=(family, 8), fg=C["subtext"], bg=bg).pack(
            anchor="w", padx=12)
        box = tk.Frame(self, bg=C["card"])
        box.pack(fill=tk.X, padx=12, pady=(0, 6))
        for st in self.sets:
            var = tk.BooleanVar(master=self, value=bool(st.get("checked")) and self.source == "sets")
            self.set_vars[st["id"]] = var
            label = t("onbridge_set_row", name=st.get("name") or st["id"], n=st.get("n", 0))
            why = str(st.get("why") or "")
            if why:
                label += f" - {why}"
            chk = tk.Checkbutton(box, text=label, variable=var, font=(family, 9), fg=C["text"], bg=C["card"],
                                 selectcolor=C["overlay"], activebackground=C["card"], anchor="w",
                                 state=tk.DISABLED if why or self.on_source is None else tk.NORMAL,
                                 command=lambda x=st["id"]: self._on_set(x))
            chk.pack(fill=tk.X, padx=6, pady=1)
            self.set_checks[st["id"]] = chk

    def _checked_sets(self) -> list:
        return [x for x, v in self.set_vars.items() if v.get()]

    def _apply_source(self, source: str, ids: list) -> bool:
        """on_source; an error stays in the window (the ticks go back), else the window opens anew."""
        err = self.on_source(source, ids) if self.on_source is not None else "no host"
        if err:
            self.src_var.set(self.source)
            for x, v in self.set_vars.items():
                v.set(x in self._initial_sets())
            self.warn_label.configure(text=str(err))
            return False
        self.destroy()
        if self.on_reopen is not None:
            self.on_reopen()
        return True

    def _initial_sets(self) -> list:
        return [st["id"] for st in self.sets if st.get("checked")] if self.source == "sets" else []

    def _on_source(self) -> bool:
        value = self.src_var.get()
        if value == self.source:
            return False
        if value == "sets" and not self._checked_sets():
            self.src_var.set(self.source)
            self.warn_label.configure(text=t("onbridge_sets_pick"))
            return False
        return self._apply_source(value, self._checked_sets() if value == "sets" else [])

    def _on_set(self, set_id: str) -> bool:
        """A tick on a set: in the sets mode - the set joins / leaves the pool at once (the last one is refused by the
        host); in the group mode a tick only prepares the choice - "⭐ наборов избранного" applies it."""
        if self.source != "sets":
            self.warn_label.configure(text="")
            return False
        return self._apply_source("sets", self._checked_sets())

    def drop(self) -> bool:
        """"Удалить текущий мост": it leaves the pool, the next one takes the hop; the window opens anew."""
        if self.on_drop is None or str(self.btn_drop.cget("state")) == tk.DISABLED:
            return False
        err = self.on_drop()
        if err:
            self.warn_label.configure(text=str(err))
            return False
        self.destroy()
        if self.on_reopen is not None:
            self.on_reopen()
        return True

    def _radio(self, parent, value: str, label: str, family: str) -> tk.Radiobutton:
        rb = tk.Radiobutton(parent, text=label, value=value, variable=self.pref_var, font=(family, 9),
                            fg=self.C["text"], bg=self.C["card"], selectcolor=self.C["overlay"],
                            activebackground=self.C["card"], activeforeground=self.C["text"], anchor="w")
        rb.pack(side=tk.LEFT, fill=tk.X)
        return rb

    def _on_pool(self, sid: str) -> None:
        """An unticked bridge cannot be the preferred one: the choice goes back to auto."""
        if not self.pool_vars[sid].get() and self.pref_var.get() == sid:
            self.pref_var.set(self.AUTO)
        self._sync()

    def _on_pref(self) -> None:
        """Preferring a bridge puts it back into the pool."""
        sid = self.pref_var.get()
        if sid in self.pool_vars and not self.pool_vars[sid].get():
            self.pool_vars[sid].set(True)
        self._sync()

    def _sync(self) -> None:
        empty = bool(self.bridges) and not any(v.get() for v in self.pool_vars.values())
        try:
            self.warn_label.configure(text=t("onbridge_all_off") if empty else "")
            self.btn_save.configure(state=tk.DISABLED if empty or not self.bridges else tk.NORMAL)
        except tk.TclError:
            pass

    def selected(self) -> tuple:
        """(pref sid or "" for auto, [excluded sids] in the order of the list)."""
        exclude = [s for s, v in self.pool_vars.items() if not v.get()]
        pref = self.pref_var.get()
        return (pref if pref in self.pool_vars and pref not in exclude else self.AUTO), exclude

    def save(self) -> bool:
        if str(self.btn_save.cget("state")) == tk.DISABLED:
            return False
        pref, exclude = self.selected()
        self.destroy()
        self.on_save(pref, exclude)
        return True

    def advanced(self) -> None:
        if self.on_advanced is not None:
            self.destroy()
            self.on_advanced()


class MigrateDialog(tk.Toplevel):
    """Confirmation of the move: one row per classic On-Bridge proxy of `plan` (onbridge_migrate.plan:
    {"sid", "name", "port", "pref", "action": "chain"|"skip", "why"}), then `on_confirm()`."""

    def __init__(self, master: tk.Misc, plan: list, on_confirm: Callable[[], Any], names: Optional[dict] = None,
                 colors: Optional[dict] = None, family: str = "Segoe UI", show: bool = True):
        super().__init__(master)
        C = dict(colors or {})
        for key, value in (("bg", "#1e1e2e"), ("card", "#313244"), ("text", "#cdd6f4"), ("subtext", "#a6adc8"),
                           ("muted", "#6c7086"), ("overlay", "#45475a"), ("blue", "#89b4fa"),
                           ("yellow", "#f9e2af")):
            C.setdefault(key, value)
        self.plan = list(plan or [])
        self.on_confirm = on_confirm
        names = names or {}
        todo = [p for p in self.plan if p.get("action") == "chain"]
        bg = C["bg"]
        self.title(t("onbridge_migrate_title"))
        self.configure(bg=bg)
        self.resizable(False, False)
        self.transient(master)
        tk.Label(self, text=t("onbridge_migrate_head"), font=(family, 9), fg=C["text"], bg=bg, justify=tk.LEFT,
                 wraplength=_px(self, 520)).pack(anchor="w", padx=12, pady=(10, 6))
        box = tk.Frame(self, bg=C["card"])
        box.pack(fill=tk.X, padx=12)
        self.rows = []
        shown = self.plan[:40]
        for p in shown:
            name = f"{p.get('name') or p.get('sid', '')} :{p.get('port', '')}"
            if p.get("action") == "chain":
                pref = p.get("pref") or ""
                text = f"⛓ {name} - {t('onbridge_migrate_row_chain')}"
                if pref:
                    text += " · " + t("onbridge_migrate_row_pref", bridge=names.get(pref, pref))
                fg = C["text"]
            else:
                text = f"· {name} - {t('onbridge_migrate_row_skip', why=p.get('why') or '-')}"
                fg = C["muted"]
            self.rows.append(text)
            tk.Label(box, text=text, font=(family, 9), fg=fg, bg=C["card"], anchor="w", justify=tk.LEFT,
                     wraplength=_px(self, 500)).pack(anchor="w", padx=8, pady=1)
        if len(self.plan) > len(shown):
            tk.Label(box, text=f"… +{len(self.plan) - len(shown)}", font=(family, 9), fg=C["muted"],
                     bg=C["card"]).pack(anchor="w", padx=8, pady=1)
        if not self.plan:
            tk.Label(box, text=t("onbridge_migrate_nothing"), font=(family, 9), fg=C["muted"],
                     bg=C["card"]).pack(anchor="w", padx=8, pady=6)
        bar = tk.Frame(self, bg=bg)
        bar.pack(fill=tk.X, padx=12, pady=10)
        tk.Button(bar, text=t("btn_cancel"), font=(family, 9), bg=C["overlay"], fg=C["text"], relief=tk.FLAT,
                  padx=12, pady=3, command=self.destroy).pack(side=tk.RIGHT)
        self.btn_go = tk.Button(bar, text=t("onbridge_migrate_btn_go", n=len(todo)), font=(family, 9, "bold"),
                                bg=C["blue"], fg=C["bg"], relief=tk.FLAT, padx=12, pady=3, command=self.confirm,
                                state=tk.NORMAL if todo else tk.DISABLED)
        self.btn_go.pack(side=tk.RIGHT, padx=(0, 6))
        self.bind("<Escape>", lambda e: self.destroy())
        _show_modal(self, master, show)

    def confirm(self) -> bool:
        if str(self.btn_go.cget("state")) == tk.DISABLED:
            return False
        self.destroy()
        self.on_confirm()
        return True
