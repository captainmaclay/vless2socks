"""Dialogs of mod "profiles" (MODS_STAGE4_PLAN.md 5.B step 6): everything the host's gui.py did for a
SystemProfile before stage 4 (G11 / G12 / G16), now in the mod's own process with the mod's Tk root as master.

The host sends ACTION {"card", "id", "args"} to the mod's control port; profiles_console.py hands it to
Dialogs.dispatch() on the Tk thread. Data changes go through store.Store (load -> change -> save); the host is
asked only for nodes (host_api.HostAPI: NODE_LIST, NODE_SHOW, NODE_CHECK_IP, NODE_SET_ON_BRIDGE,
NODE_BRIDGE_SETUP). Slow work (IPC, the running-set check, store writes) runs in background threads; Tk is
touched only on the Tk thread (ui()).

The mod usually runs in the background (no window): dialogs then get a tiny, invisible anchor window at the
pointer as their master, raised with focus_force, so they come up in front (the host calls
AllowSetForegroundWindow before every ACTION).
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Optional

import host_api
import profile_delete
import profile_tails
import system_profiles as sp
import wsl_gui_update
from texts import t

PICK_PAGE = 6                     # nodes per page of the "Pick a SystemProxy" window (SPEC 8.4)

C = {"bg": "#1e1e2e", "surface": "#181825", "card": "#252538", "control": "#313244", "overlay": "#313244",
     "hover": "#45475a", "text": "#cdd6f4", "subtext": "#a6adc8", "muted": "#6c7086", "red": "#f38ba8",
     "green": "#a6e3a1", "yellow": "#f9e2af", "blue": "#89b4fa", "peach": "#fab387", "teal": "#94e2d5",
     "purple": "#cba6f7"}
try:
    from macui import MAC                         # host library (allowed): the main window's button colours
except Exception:                                 # pragma: no cover
    MAC = {"accent": "#0a84ff", "control": "#3a3a40", "label": "#f2f2f7", "dark_btn": "#2c2c33",
           "dark_btn_hi": "#3a3a42"}

ACTIONS = ("create", "logical", "rename", "set_email", "set_manual_ip", "open_component", "service_names",
           "chrome", "repin", "context_menu", "reorder", "bulk_update_wsl_gui", "bulk_delete", "node_menu",
           "unpin")


# ── pure helpers (no Tk) ──
def is_bridge_node(node: Optional[dict]) -> bool:
    """The node is itself a bridge (NODE "bridge_node"; "bridge" is true too unless _ipc_ip_fields put the
    IP part of an On-Bridge node there)."""
    return bool(node) and (node.get("bridge_node") is True or node.get("bridge") is True)


def bridge_part(node: Optional[dict]) -> Optional[dict]:
    """The bridge part of an On-Bridge node (the host's _ipc_ip_fields "bridge" dict), None otherwise."""
    if not node:
        return None
    for key in ("bridge_view", "bridge_info", "bridge"):
        v = node.get(key)
        if isinstance(v, dict):
            return v
    return None


def shows_bridge(node: Optional[dict]) -> bool:
    return bool(node) and bool(node.get("on_bridge")) and not is_bridge_node(node)


def node_name(node: dict) -> str:
    return str(node.get("name") or node.get("sid") or f":{host_api.node_port(node)}")


def target_text(node: dict) -> str:
    """The new node in the repin prompt: 'Proxy-n "<name>" (порт P, IP X, Country)' (gui _sp_target_text)."""
    sid = node.get("sid") or ""
    ip, country = node.get("ip", "") or "", node.get("country", "") or ""
    parts = [f"IP {ip}" if ip else "", country if country not in ("", "Unknown") else ""]
    extra = "".join(f", {x}" for x in parts if x)
    return (f"{sid} " if sid else "") + f"\"{node_name(node)}\" (порт {host_api.node_port(node)}{extra})"


def node_desc(node: dict) -> str:
    """'Proxy-n · name :port · IP · Country' (gui _sp_node_desc)."""
    ip, country = node.get("ip", "") or "", node.get("country", "") or ""
    extra = " · ".join(x for x in (ip, country if country != "Unknown" else "") if x)
    sid = node.get("sid") or ""
    return (f"{sid} · " if sid else "") + f"{node_name(node)} :{host_api.node_port(node)}" + (f" · {extra}" if extra else "")


def repin_candidates(nodes: Optional[list], data: dict) -> list:
    """Nodes a profile may move to: System_Proxy flag, not pinned to any SystemProfile; running first."""
    pinned = {p.get("pinned_port") for p in data.get("profiles") or [] if p.get("pinned_port") is not None}
    free = [n for n in nodes or [] if sp.is_system_proxy(n) and host_api.node_port(n) not in pinned]
    return sorted(free, key=lambda n: (not n.get("running"), float(n.get("order") or 0), host_api.node_port(n) or 0))


def current_text(profile: dict, node: Optional[dict]) -> str:
    """The pinned node of the repin / delete prompt: 'Proxy-n "name" (порт P, IP X)', '' when not pinned."""
    if profile.get("pinned_port") is None:
        return ""
    ip = (node or {}).get("ip", "") or ""
    sid = (node or {}).get("sid") or profile.get("pinned_sid") or ""
    name = node_name(node) if node is not None else t("sp_node_missing")
    return (f"{sid} " if sid else "") + f"\"{name}\" (порт {profile['pinned_port']}" + (f", IP {ip})" if ip else ")")


def service_lines(profile: dict, node: Optional[dict]) -> list:
    """(label, value) lines of the "…" menu of a profile card (gui service_name_lines(None, pid))."""
    lines = [(t("sid_service"), sp.profile_sid(profile)), (t("sid_user_name"), profile.get("name") or "-")]
    if node is not None:
        lines.append((t("sid_pinned_node"), f"{node.get('sid') or '?'} ({node_name(node)} :{profile['pinned_port']})"))
    elif profile.get("pinned_sid"):
        lines.append((t("sid_pinned_node"), f"{profile['pinned_sid']} (:{profile.get('pinned_port')})"))
    return lines


def error_text(err: Exception) -> str:
    """The user's text of a refused operation (gui _sp_error)."""
    code = getattr(err, "code", "")
    detail = getattr(err, "detail", "")
    if code == "readonly":
        return t("sp_err_readonly", error=detail)
    if code == "host_down":
        return t("err_host_down")
    if code == "running":
        procs = getattr(err, "processes", []) or []
        return t("sp_err_running", id=detail) + ("\n\n" + "\n".join(procs[:12]) if procs else "")
    text = t(f"sp_err_{code}", id=detail, port=detail, error=detail) if code else str(err)
    if text == f"sp_err_{code}":                      # no translation for this code
        text = str(err)
    return f"{text}\n\n{detail}" if detail and detail not in text else text


def keys_of(args: list) -> list:
    """Host-appended keys of a section action: [[k1, k2]] or [k1, k2] -> [int, ...]."""
    if len(args) == 1 and isinstance(args[0], (list, tuple)):
        args = list(args[0])
    return [int(k) for k in args]


class Dialogs:
    def __init__(self, root, store, host, *, colors: Optional[dict] = None,
                 log: Callable[[str], None] = lambda m: None,
                 bg: Optional[Callable[[Callable[[], Any]], None]] = None,
                 ui: Optional[Callable[[Callable[[], Any]], None]] = None,
                 on_refused: Callable[[], None] = lambda: None,
                 show_console: Callable[[], None] = lambda: None,
                 show: bool = True, offscreen: bool = False) -> None:
        import tkinter as tk
        self.tk = tk
        self.root = root
        self.store = store
        self.host = host
        self.c = {**C, **(colors or {})}
        self.log = log
        self._bg = bg
        self._ui = ui
        self.on_refused = on_refused          # inline edit refused: the cards are pushed again (old value back)
        self.show_console = show_console
        self.show = show                      # False: windows built withdrawn (checks only)
        self.offscreen = offscreen            # tests: the anchor window lives at -3000,-3000
        self._anchor = None
        self.last: dict = {}                  # last window / menu of each kind (tests, re-use)
        self.tails_win = None

    # ── threads ──
    def bg(self, fn: Callable[[], Any]) -> None:
        if self._bg is not None:
            self._bg(fn)
            return
        threading.Thread(target=fn, daemon=True, name="profiles-dialog-bg").start()

    def ui(self, fn: Callable[[], Any]) -> None:
        if self._ui is not None:
            self._ui(fn)
            return
        try:
            self.root.after(0, fn)
        except (RuntimeError, self.tk.TclError):      # the window is gone
            pass

    # ── master window ──
    def master(self, x: Optional[int] = None, y: Optional[int] = None):
        """The root when it is shown; else a tiny invisible anchor at the pointer (a withdrawn root would hide
        every transient dialog), raised so the dialogs come up in front."""
        tk = self.tk
        try:
            if self.root.winfo_viewable() and not self.offscreen:
                return self.root
        except tk.TclError:
            pass
        a = self._anchor
        try:
            if a is None or not a.winfo_exists():
                a = tk.Toplevel(self.root)
                a.overrideredirect(True)
                try:
                    a.attributes("-alpha", 0.0)
                except tk.TclError:
                    pass
                a.title("Пульт профилей")
                self._anchor = a
            if self.offscreen:
                a.geometry("1x1+-3000+-3000")
            else:
                if x is None or y is None:
                    x, y = self.root.winfo_pointerxy()
                a.geometry(f"1x1+{int(x)}+{int(y)}")
            if self.show:
                a.deiconify()
                a.lift()
                if not self.offscreen:
                    a.focus_force()
        except tk.TclError:
            return self.root
        return a

    def _popup(self, menu, x: int, y: int) -> None:
        self.master(x, y)
        if not self.show:
            return
        try:
            menu.tk_popup(int(x), int(y))
        finally:
            menu.grab_release()

    def _menu(self, parent=None):
        return self.tk.Menu(parent or self.root, tearoff=0, bg=self.c["surface"], fg=self.c["text"],
                            activebackground=self.c["hover"], activeforeground=self.c["blue"], font=("Segoe UI", 9))

    def error(self, err: Exception, parent=None) -> None:
        from tkinter import messagebox
        self.log(f"⚠️ {err}")
        if self.show:
            messagebox.showerror(t("sp_title"), error_text(err), parent=parent or self.master())

    def info(self, text: str, parent=None) -> None:
        from tkinter import messagebox
        if self.show:
            messagebox.showinfo(t("sp_title"), text, parent=parent or self.master())

    def ask(self, text: str, parent=None) -> bool:
        from tkinter import messagebox
        return bool(messagebox.askyesno(t("sp_title"), text, parent=parent or self.master()))

    def askstring(self, text: str, initial: str, parent=None) -> Optional[str]:
        from tkinter import simpledialog
        return simpledialog.askstring(t("sp_title"), text, initialvalue=initial, parent=parent or self.master())

    def _store_bg(self, work: Callable[[], Any], done: Optional[Callable[[Any], Any]] = None,
                  refused: Optional[Callable[[], None]] = None) -> None:
        """work() off the Tk thread; done(result) or the error on the Tk thread."""
        def run():
            try:
                res = work()
            except (sp.SystemProfileError, OSError, ValueError) as e:
                err = e
                self.ui(lambda: (self.error(err), refused and refused()))
                return
            if done is not None:
                self.ui(lambda: done(res))
        self.bg(run)

    def _profile(self, pid: int) -> Optional[dict]:
        data, _ = self.store.read()
        try:
            return sp.get(data, int(pid))
        except sp.SystemProfileError:
            return None

    # ── ACTION dispatch (Tk thread) ──
    def dispatch(self, action: dict) -> bool:
        """One ACTION from the host; False (with a log line) for an unknown id or bad args."""
        aid = (action or {}).get("id")
        args = list((action or {}).get("args") or [])
        try:
            if aid == "create":
                self.create()
            elif aid == "logical":
                self.prompt_logical(int(args[0]))
            elif aid == "rename":
                self.prompt_rename(int(args[0]))
            elif aid == "set_email":
                self.set_email(int(args[0]), str(args[1]) if len(args) > 1 else "")
            elif aid == "set_manual_ip":
                self.set_manual_ip(int(args[0]), str(args[1]) if len(args) > 1 else "")
            elif aid == "open_component":
                self.open_component(int(args[0]), str(args[1]))
            elif aid == "service_names":
                self.service_names(int(args[0]), *[int(a) for a in args[1:3]])
            elif aid == "chrome":
                self.chrome(int(args[0]))
            elif aid == "repin":
                self.repin(int(args[0]))
            elif aid == "context_menu":
                self.context_menu(int(args[0]), *[int(a) for a in args[1:3]])
            elif aid == "reorder":
                self.reorder(keys_of(args))
            elif aid == "bulk_update_wsl_gui":
                self.update_wsl_gui(keys_of(args))
            elif aid == "bulk_delete":
                self.profile_delete(keys_of(args))
            elif aid == "node_menu":
                self.node_menu(int(args[0]), *[int(a) for a in args[1:3]])
            elif aid == "unpin":
                self.unpin_flow(int(args[0]))
            else:
                self.log(f"ACTION: unknown id {aid!r}")
                return False
        except (IndexError, TypeError, ValueError) as e:
            self.log(f"ACTION {aid}: bad args {args!r} ({e})")
            return False
        return True

    # ── create / number / name / email / manual IP (gui 7600-7752) ──
    def create(self, done: Optional[Callable[[dict], Any]] = None) -> None:
        self._store_bg(self.store.create, done)

    def prompt_logical(self, pid: int) -> None:
        """Click on {L}: a new logical number; a number of another profile is swapped, shortcuts follow."""
        p = self._profile(pid)
        if p is None:
            return
        while True:
            res = self.askstring(t("sp_logical_prompt", id=pid), str(p.get("logical", "")))
            if res is None:
                return
            try:
                self.store.set_logical(pid, res)
                return
            except sp.SystemProfileError as e:
                if e.code == "bad_logical":
                    try:
                        self.root.bell()
                    except self.tk.TclError:
                        pass
                    continue
                self.error(e)
                return
            except OSError as e:
                self.error(e)
                return

    def prompt_rename(self, pid: int) -> None:
        p = self._profile(pid)
        if p is None:
            return
        res = self.askstring(t("sp_rename_prompt", id=pid), p.get("name", ""))
        if res is not None:
            self._store_bg(lambda: self.store.set_name(pid, res))

    def set_email(self, pid: int, text: str) -> None:
        """Inline edit of the email badge (the host ended the edit; the new value comes with the next push)."""
        self._store_bg(lambda: self.store.set_email_manual(pid, text), refused=self.on_refused)

    def set_manual_ip(self, pid: int, text: str) -> None:
        self._store_bg(lambda: self.store.set_manual_ip(pid, text), refused=self.on_refused)

    # ── components / Chrome / "…" ──
    def open_component(self, pid: int, kind: str) -> Optional[str]:
        """CLI / GUI / WSL-CLI badge: start its shortcut {L}_CLI / {L}_GUI / {L}_WSL_CLI (same chain as the Desktop)."""
        from tkinter import messagebox
        p = self._profile(pid)
        if p is None:
            return None
        lnk = sp.find_shortcut(kind, p["logical"])
        name = sp.shortcut_name(kind, p["logical"])
        if lnk is None:
            self.log(f"🧩 Profile-{pid}: {name} not found in the shortcut folders")
            if self.show:
                messagebox.showwarning(host_api.HOST_NAME, t("sp_shortcut_missing", name=name), parent=self.master())
            return None
        if str(kind).lower() == "cli":
            try:
                import profiles_console
                if profiles_console.open_cli_in_herdr(int(pid), lnk):
                    self.log(f"🧩 Profile-{pid}: {name} started in herdr")
                    return name
            except Exception as e:                   # never no CLI at all: the shortcut below
                self.log(f"🧩 Profile-{pid}: herdr: {e}")
        try:
            os.startfile(str(lnk))
            self.log(f"🧩 Profile-{pid}: {name} started")
        except OSError as e:
            self.log(f"🧩 Profile-{pid}: {name}: {e}")
            if self.show:
                messagebox.showerror(host_api.HOST_NAME, f"{name}: {e}", parent=self.master())
        return name

    def chrome(self, pid: int) -> None:
        """Chrome of the port the profile is pinned to NOW (read at the click, SPEC 19), IP check first."""
        def work():
            import chrome_launch
            try:
                port = sp.port_of_profile(pid)
                chrome_launch.ensure_instance(port)
                self.log(f"🌐 Profile-{pid}: {chrome_launch.launch(port, pid, label=f'Chrome Profile-{pid}')}")
            except Exception as e:
                self.log(f"🌐 Profile-{pid}: {e}")
                if "проверка IP" not in str(e):                # a failed IP check is toasted by verify_and_notify
                    chrome_launch.toast_failure(f"Chrome Profile-{pid}", str(e))
        self.bg(work)

    def service_names(self, pid: int, x: Optional[int] = None, y: Optional[int] = None) -> None:
        """"…": service name, the user's name, the pinned node; a click copies the value (at the pointer)."""
        if x is None or y is None:
            x, y = self.root.winfo_pointerxy()

        def fetch():
            nodes = self.host.node_list()
            self.ui(lambda: self._service_menu(pid, nodes, x, y))
        self.bg(fetch)

    def _service_menu(self, pid: int, nodes, x: int, y: int):
        p = self._profile(pid)
        if p is None:
            return None
        menu = self._menu()
        node = host_api.by_port(nodes, p.get("pinned_port"))
        for label, value in service_lines(p, node):
            menu.add_command(label=f"{label}: {value}", command=lambda v=value: self.copy(v))
        menu.add_separator()
        menu.add_command(label=t("sid_hint"), state=self.tk.DISABLED)
        self.last["service_menu"] = menu
        self._popup(menu, x, y)
        return menu

    def copy(self, text: str) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(str(text).split(" (")[0])
            self.log(f"📋 {text}")
        except self.tk.TclError:
            pass

    # ── card context menu (gui _open_sp_context_menu 7786-7830) ──
    def context_menu(self, pid: int, x: Optional[int] = None, y: Optional[int] = None) -> None:
        if x is None or y is None:
            x, y = self.root.winfo_pointerxy()

        def fetch():
            nodes = self.host.node_list()
            self.ui(lambda: self._context_menu(pid, nodes, x, y))
        self.bg(fetch)

    def _context_menu(self, pid: int, nodes, x: int, y: int):
        tk = self.tk
        p = self._profile(pid)
        if p is None:
            return None
        menu = self._menu()
        menu.add_command(label=f"🧩 {{{p['logical']}}} · {p.get('name') or f'Profile-{pid}'}", state=tk.DISABLED)
        menu.add_separator()
        port = p.get("pinned_port")
        node = host_api.by_port(nodes, port)
        if node is not None:
            menu.add_command(label=t("sp_ctx_open_node", name=node_name(node), port=port),
                             command=lambda: self.bg(lambda: self.host.node_show(port)))
        menu.add_command(label=t("sp_ctx_change_node"), command=lambda: self.repin(pid))
        if port is not None:
            menu.add_command(label=t("sp_ctx_unpin"), command=lambda: self.unpin_flow(pid))
        if node is not None:
            via_var = tk.BooleanVar(master=self.root, value=bool(node.get("on_bridge")))
            menu._vars = [via_var]
            menu.add_separator()
            sid = node.get("sid") or ""
            # OpenVPN cannot ride the bridge of a chain: On-Bridge is not available (SPEC 15.8 A3) - gray, with why
            ovpn = node.get("proto") == "openvpn" and not node.get("on_bridge")
            label = (f"⛓ {t('ctx_onbridge_unavailable', why=t('onbridge_openvpn'))}" if ovpn
                     else f"⛓ {t('sp_ctx_on_bridge', port=port)}")
            menu.add_checkbutton(label=label, variable=via_var,
                                 state=tk.DISABLED if (is_bridge_node(node) or not sid or ovpn) else tk.NORMAL,
                                 command=lambda: self._on_bridge(sid, bool(via_var.get())))
            menu.add_command(label=f"🌐 {t('sp_ctx_check_ip', port=port)}", command=lambda: self.check_ip(port))
            if shows_bridge(node):
                menu.add_command(label=f"🌐🌉 {t('ctx_check_ip_bridge')}", command=lambda: self.check_ip(port, True))
                menu.add_command(label=f"🌉 {t('ctx_bridge_setup')}",
                                 command=lambda: self.bg(lambda: self.host.node_bridge_setup(port)))
        menu.add_separator()
        menu.add_command(label=t("sp_ctx_update_wsl_gui"), command=lambda: self.update_wsl_gui([pid]),
                         state=tk.NORMAL if wsl_gui_update.has_gui(p) else tk.DISABLED)
        menu.add_separator()
        menu.add_command(label=t("sp_ctx_rename"), command=lambda: self.prompt_rename(pid))
        menu.add_command(label=t("sp_ctx_delete_full"), foreground=self.c["red"], activeforeground=self.c["red"],
                         command=lambda: self.profile_delete([pid]))
        self.last["context_menu"] = menu
        self._popup(menu, x, y)
        return menu

    def _on_bridge(self, sid: str, on: bool) -> None:
        def work():
            reply = self.host.node_set_on_bridge(sid, on)
            err = host_api.error_of(reply, t("err_host_down"))
            if err:
                self.ui(lambda: self.error(RuntimeError(f"On-Bridge {sid}: {err}")))
        self.bg(work)

    def check_ip(self, port: int, bridge: bool = False) -> None:
        def work():
            reply = self.host.node_check_ip(port, bridge)
            err = host_api.error_of(reply, t("err_host_down"))
            if err:
                self.ui(lambda: self.error(RuntimeError(f"Check IP :{port}: {err}")))
            else:
                self.log(t("check_ip_started", port=port))
        self.bg(work)

    # ── node popup of the host's proxy card (gui _add_sp_node_menu / _sp_pin 7832-7876) ──
    def node_menu(self, port: int, x: Optional[int] = None, y: Optional[int] = None):
        tk = self.tk
        if x is None or y is None:
            x, y = self.root.winfo_pointerxy()
        data, err = self.store.read()
        if err:
            self.error(sp.SystemProfileError("readonly", err))
            return None
        menu = self._menu()
        menu.add_command(label=t("node_menu_title", port=port), state=tk.DISABLED)
        menu.add_separator()
        mine = sp.profile_for_port(data, port)
        if mine is not None:
            menu.add_command(label=t("node_menu_open_console"), command=self.show_console)
            menu.add_command(label=t("sp_ctx_unpin"), command=lambda: self.unpin_flow(mine["id"]))
        else:
            for p in sp.ordered(data):
                title = f"{{{p['logical']}}} · {p.get('name') or 'Profile-' + str(p['id'])}"
                if p.get("pinned_port") is not None:
                    # pinning is permanent: a pinned profile changes its node only by the agent
                    menu.add_command(label=t("sp_attach_taken", title=title, port=p["pinned_port"]), state=tk.DISABLED)
                else:
                    menu.add_command(label=title, command=lambda pid=p["id"]: self.pin(pid, port))
            if data.get("profiles"):
                menu.add_separator()
            menu.add_command(label=t("sp_ctx_attach_new"), command=lambda: self.create_and_pin(port))
        self.last["node_menu"] = menu
        self._popup(menu, x, y)
        return menu

    def pin(self, pid: int, port: int) -> None:
        self._store_bg(lambda: self.store.pin(pid, port))

    def create_and_pin(self, port: int) -> None:
        def work():
            created = self.store.create()
            return self.store.pin(created["id"], port)
        self._store_bg(work)

    # ── unpin / delete (gui _sp_unpin_flow 7878-7906, _sp_delete 7754-7784) ──
    def unpin_flow(self, pid: int) -> None:
        """Unpin only with the set's processes stopped (7.6); the check (WSL call) runs off the Tk thread."""
        p = self._profile(pid)
        if p is None or p.get("pinned_port") is None:
            return
        port = p["pinned_port"]
        self.log(f"🧩 Profile-{pid}: checking that its CLI / GUI are stopped...")

        def check():
            running = self.store.running(pid)
            self.ui(lambda: finish(running))

        def finish(running):
            from tkinter import messagebox
            if running:
                if self.show:
                    messagebox.showerror(t("sp_title"), t("sp_err_running", id=pid) + "\n\n" + "\n".join(running[:12]),
                                         parent=self.master())
                return
            if not self.ask(t("sp_unpin_confirm", id=pid, port=port)):
                return
            self._store_bg(lambda: self.store.unpin(pid, check=False))
        self.bg(check)

    def delete_flow(self, pid: int) -> None:
        """Delete a profile with no pinned node and its set stopped; its tails are cleaned in the background."""
        p = self._profile(pid)
        if p is None:
            return
        if p.get("pinned_port") is not None:
            self.error(sp.SystemProfileError("pinned", str(p["pinned_port"])))
            return
        if not self.ask(t("sp_delete_confirm", id=pid, backup=profile_tails.BACKUP_ROOT)):
            return

        def check():
            running = self.store.running(pid)
            self.ui(lambda: finish(running))

        def finish(running):
            from tkinter import messagebox
            if running:
                if self.show:
                    messagebox.showerror(t("sp_title"), t("sp_err_running_delete", id=pid) + "\n\n"
                                         + "\n".join(running[:12]), parent=self.master())
                return
            self._store_bg(lambda: self.store.delete(pid, check=False))
        self.bg(check)

    # ── order / bulk ──
    def reorder(self, ids: list) -> None:
        """Drop inside the section (the host turned ⇅ off already): ids top to bottom -> dnd_pos."""
        self._store_bg(lambda: self.store.set_positions(ids))

    def profile_delete(self, pids: list):
        """🗑 Удалить профиль: the window with the prompt for an agent (profile_delete.py, SPEC 7.10)."""
        data, _ = self.store.read()

        def open_win(nodes):
            def node_text(p):
                return current_text(p, host_api.by_port(nodes, p.get("pinned_port")))
            colors = {k: self.c[k] for k in ("bg", "surface", "text", "subtext", "muted", "red", "peach", "blue")}
            colors["control"] = self.c["hover"]
            self.last["profile_delete"] = profile_delete.open_window(
                self.master(), pids, colors, data=data, node_text=node_text, show=self.show, log=self.log)

        def fetch():
            nodes = self.host.node_list()
            self.ui(lambda: open_win(nodes))
        self.bg(fetch)

    def update_wsl_gui(self, pids: list):
        """⬆ Обновить GUI_WSL версию of the profiles (wsl_gui_update.py)."""
        from tkinter import messagebox
        if not pids:
            if self.show:
                messagebox.showinfo(wsl_gui_update.TITLE, t("update_wsl_gui_none"), parent=self.master())
            return None
        colors = {k: self.c[k] for k in ("bg", "surface", "text", "muted", "green", "red")}
        colors["purple"] = "#b9a3ff"
        win = wsl_gui_update.run_with_window(self.master(), pids, colors,
                                             on_done=lambda res: self.ui(self.store.notify))
        self.last["update_wsl_gui"] = win
        return win

    # ── "Change SystemProxy" window + "Pick a SystemProxy" (gui 7923-8236) ──
    def repin(self, pid: int) -> None:
        def fetch():
            nodes = self.host.node_list()
            self.ui(lambda: self.open_repin(pid, nodes))
        self.bg(fetch)

    def open_repin(self, pid: int, nodes: Optional[list]):
        """"Change SystemProxy" window (SPEC 8.4): it changes nothing itself (I6) - it builds the prompt for an
        agent working by SYSTEM_PROFILE_REPIN_SPEC.md; the new SystemProxy is picked from the free nodes."""
        tk = self.tk
        from tkinter import scrolledtext
        c = self.c
        profile = self._profile(pid)
        if profile is None:
            return None
        node = host_api.by_port(nodes, profile.get("pinned_port"))
        current = current_text(profile, node)
        try:
            template = sp.REPIN_TEMPLATE.read_text(encoding="utf-8")
        except OSError as err:
            self.error(err)
            return None
        opened = time.strftime("%d.%m.%Y %H:%M")
        master = self.master()
        win = tk.Toplevel(master)
        if not self.show:
            win.withdraw()
        win.title(t("sp_repin_title", title=f"{{{profile['logical']}}} · {profile.get('name') or f'Profile-{pid}'}"))
        win.configure(bg=c["bg"])
        win.transient(master)
        pad = dict(padx=14, pady=(10, 0))
        import node_tags
        tk.Label(win, text=t("sp_repin_title", title=node_tags.title_of(profile)), font=("Segoe UI", 12, "bold"),
                 fg=c["text"], bg=c["bg"], anchor="w").pack(fill=tk.X, **pad)
        now_text = "\n".join((
            f"{t('sp_repin_current')}: {current or t('sp_not_pinned')}",
            f"{t('sp_repin_email')}: {sp.shown_email(profile) or t('sp_not_signed_in')}",
            f"{t('sp_repin_manual_ip')}: {profile.get('manual_ip') or t('sp_manual_ip_none')}",
        ))
        tk.Label(win, text=now_text, font=("Segoe UI", 9), fg=c["subtext"], bg=c["bg"], justify=tk.LEFT,
                 anchor="w").pack(fill=tk.X, **pad)

        pick_row = tk.Frame(win, bg=c["bg"])
        pick_row.pack(fill=tk.X, **pad)
        tk.Label(pick_row, text=t("sp_repin_new"), font=("Segoe UI", 9, "bold"), fg=c["text"], bg=c["bg"],
                 anchor="w").pack(side=tk.LEFT)
        chosen: dict = {"node": None}
        choice_lbl = tk.Label(pick_row, text=t("sp_repin_none_picked"), font=("Segoe UI", 9), fg=c["subtext"],
                              bg=c["bg"], anchor="w")
        pick_btn = tk.Button(pick_row, text=t("sp_repin_pick"), bg=MAC["accent"], fg="#ffffff", relief=tk.FLAT,
                             padx=12, pady=3, font=("Segoe UI", 9, "bold"), activebackground=MAC["accent"],
                             cursor="hand2",
                             command=lambda: self.open_picker(win, repin_candidates(nodes, self.store.read()[0]),
                                                              set_target))
        pick_btn.pack(side=tk.LEFT, padx=(10, 10))
        choice_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
        win.sp_pick_button = pick_btn
        win.sp_choice_label = choice_lbl

        text = scrolledtext.ScrolledText(win, height=12, width=104, wrap=tk.WORD, font=("Consolas", 9),
                                         bg=c["surface"], fg=c["text"], relief=tk.FLAT, borderwidth=0)
        text.pack(fill=tk.BOTH, expand=True, padx=14, pady=(10, 0))
        text.tag_configure("todo", background=c["yellow"], foreground="#1d1d1f")
        win.sp_text = text

        def copy_button(parent, command):
            return tk.Button(parent, command=command, relief=tk.FLAT, padx=12, pady=4, fg="#ffffff",
                             font=("Segoe UI", 9, "bold"), activebackground=MAC["accent"],
                             activeforeground="#ffffff", disabledforeground=c["subtext"], cursor="hand2")

        def set_copy_state(btn, hint, enabled: bool, hint_text: str = "") -> None:
            btn.config(state=tk.NORMAL if enabled else tk.DISABLED,
                       bg=MAC["accent"] if enabled else MAC["control"], cursor="hand2" if enabled else "arrow")
            hint.config(text="" if enabled else hint_text)

        repin_row = tk.Frame(win, bg=c["bg"])
        repin_row.pack(fill=tk.X, padx=14, pady=(6, 0))

        pinned = profile.get("pinned_port") is not None
        tk.Label(win, text=t("sp_install_head", port=profile["pinned_port"]) if pinned else t("sp_install_head_none"),
                 font=("Segoe UI", 9, "bold"), fg=c["text"], bg=c["bg"], anchor="w").pack(fill=tk.X, padx=14,
                                                                                         pady=(14, 0))
        install_text = scrolledtext.ScrolledText(win, height=6, width=104, wrap=tk.WORD, font=("Consolas", 9),
                                                 bg=c["surface"], fg=c["text"], relief=tk.FLAT, borderwidth=0)
        install_text.pack(fill=tk.BOTH, expand=True, padx=14, pady=(6, 0))
        win.sp_install_text = install_text
        win.sp_install_prompt = ""
        if pinned:
            try:
                win.sp_install_prompt = sp.render_install_prompt(sp.install_values(profile, current, now=opened))
            except (OSError, sp.SystemProfileError) as err:
                self.log(f"⚠️ Profile-{pid}: install prompt not built ({err})")
        install_text.insert("1.0", win.sp_install_prompt or t("sp_install_unpinned"))
        install_text.config(state=tk.DISABLED)
        install_row = tk.Frame(win, bg=c["bg"])
        install_row.pack(fill=tk.X, padx=14, pady=(6, 0))

        tk.Label(win, text=t("sp_repin_warning", id=pid), font=("Segoe UI", 9), fg=c["peach"], bg=c["bg"],
                 justify=tk.LEFT, anchor="w", wraplength=760).pack(fill=tk.X, **pad)
        bar = tk.Frame(win, bg=c["bg"])
        bar.pack(fill=tk.X, padx=14, pady=12)

        def target() -> str:
            n = chosen["node"]
            return target_text(n) if n is not None else ""

        def set_target(n) -> None:
            chosen["node"] = n
            choice_lbl.config(text=target_text(n) if n is not None else t("sp_repin_none_picked"),
                              fg=c["text"] if n is not None else c["subtext"])
            copy_btn.config(text=t("sp_repin_copy"))
            render()

        def render(*_):
            values = sp.repin_values(profile, current, target(), now=opened)
            prompt = sp.render_repin_prompt(values, template)
            text.config(state=tk.NORMAL)
            text.delete("1.0", tk.END)
            text.insert("1.0", prompt)
            start = "1.0"
            while True:
                pos = text.search(sp.TARGET_PLACEHOLDER, start, stopindex=tk.END)
                if not pos:
                    break
                end = f"{pos}+{len(sp.TARGET_PLACEHOLDER)}c"
                text.tag_add("todo", pos, end)
                start = end
            text.config(state=tk.DISABLED)
            set_copy_state(copy_btn, copy_hint, bool(target()), t("sp_repin_copy_hint"))
            win.sp_prompt = prompt

        def copy():
            render()
            win.clipboard_clear()
            win.clipboard_append(win.sp_prompt)
            copy_btn.config(text=t("sp_repin_copied"))
            self.log(f"🧩 Profile-{pid}: repin prompt copied (new SystemProxy: {target()})")

        copy_btn = copy_button(repin_row, copy)
        copy_btn.config(text=t("sp_repin_copy"))
        copy_btn.pack(side=tk.LEFT)
        copy_hint = tk.Label(repin_row, font=("Segoe UI", 9), fg=c["subtext"], bg=c["bg"], anchor="w")
        copy_hint.pack(side=tk.LEFT, padx=(10, 0))

        def copy_install():
            win.clipboard_clear()
            win.clipboard_append(win.sp_install_prompt)
            install_btn.config(text=t("sp_install_copied"))
            self.log(f"🧩 Profile-{pid}: install-set prompt copied (port {profile['pinned_port']})")

        install_btn = copy_button(install_row, copy_install)
        install_btn.config(text=t("sp_install_copy"))
        install_btn.pack(side=tk.LEFT)
        install_hint = tk.Label(install_row, font=("Segoe UI", 9), fg=c["subtext"], bg=c["bg"], anchor="w")
        install_hint.pack(side=tk.LEFT, padx=(10, 0))
        set_copy_state(install_btn, install_hint, bool(win.sp_install_prompt), t("sp_install_copy_hint"))

        tk.Button(bar, text=t("sp_repin_close"), command=win.destroy, bg=MAC["control"], fg=MAC["label"],
                  relief=tk.FLAT, padx=12, pady=4, font=("Segoe UI", 9)).pack(side=tk.RIGHT)
        win.sp_install_button = install_btn
        win.sp_install_hint = install_hint
        win.sp_copy_button = copy_btn
        win.sp_copy_hint = copy_hint
        win.sp_render = render
        win.sp_set_target = set_target
        win.sp_nodes = nodes
        render()
        if self.show:
            self._place(win, master)
            win.grab_set()
            win.lift()
            win.focus_force()
            pick_btn.focus_set()
        self.last["repin"] = win
        return win

    def _place(self, win, master) -> None:
        """Centre over the master (the console), or at the pointer when the master is the anchor."""
        try:
            win.update_idletasks()
            w, h = win.winfo_reqwidth(), win.winfo_reqheight()
            if master is self.root:
                x = master.winfo_rootx() + max(0, (master.winfo_width() - w) // 2)
                y = master.winfo_rooty() + max(0, (master.winfo_height() - h) // 3)
            else:
                x = master.winfo_rootx() - w // 2
                y = master.winfo_rooty() - h // 4
                x = max(0, min(x, win.winfo_screenwidth() - w))
                y = max(0, min(y, win.winfo_screenheight() - h))
            win.geometry(f"+{x}+{y}")
        except self.tk.TclError:
            pass

    def open_picker(self, parent, cands: list, on_pick: Callable[[dict], Any]):
        """"Pick a SystemProxy": the free SystemProxy nodes as radio toggles; a stopped node is shown but cannot
        be picked (REPIN_SPEC: node B runs). Pages of PICK_PAGE; "Pick" (or double click) -> on_pick(node)."""
        tk = self.tk
        c = self.c
        bg = c["bg"]
        dlg = tk.Toplevel(parent)
        if not self.show:
            dlg.withdraw()
        dlg.title(t("sp_pick_title"))
        dlg.configure(bg=bg)
        dlg.resizable(False, False)
        dlg.transient(parent)
        pages = max(1, (len(cands) + PICK_PAGE - 1) // PICK_PAGE)
        state = {"page": 0}
        by_key: dict = {f"n{k}": n for k, n in enumerate(cands)}
        var = tk.StringVar(dlg, value="")

        head = tk.Frame(dlg, bg=bg)
        head.pack(fill=tk.X, padx=18, pady=(14, 4))
        tk.Label(head, text=f"🧭 {t('sp_pick_title')}", font=("Segoe UI", 12, "bold"), fg=c["text"], bg=bg
                 ).pack(side=tk.LEFT)
        page_lbl = tk.Label(head, text="", font=("Segoe UI", 9), fg=c["subtext"], bg=bg)
        page_lbl.pack(side=tk.RIGHT)
        tk.Label(dlg, text=t("sp_pick_hint") if cands else t("sp_pick_empty"), font=("Segoe UI", 8),
                 fg=c["subtext"], bg=bg, wraplength=480, justify=tk.LEFT, anchor="w"
                 ).pack(fill=tk.X, padx=18, pady=(0, 6))
        body = tk.Frame(dlg, bg=bg)
        body.pack(fill=tk.BOTH, padx=18, pady=(4, 6))

        footer = tk.Frame(dlg, bg=bg)
        footer.pack(fill=tk.X, padx=18, pady=(8, 14))
        btn = dict(font=("Segoe UI", 9, "bold"), relief=tk.FLAT, padx=12, pady=3, cursor="hand2")
        ok = tk.Button(footer, text=f"{t('sp_pick_ok')} ►", state=tk.DISABLED, bg=MAC["dark_btn"], fg=c["blue"],
                       activebackground=MAC["dark_btn_hi"], activeforeground=c["blue"], highlightthickness=1,
                       highlightbackground=c["blue"], highlightcolor=c["blue"], **btn)
        ok.pack(side=tk.RIGHT)
        tk.Button(footer, text=t("btn_cancel"), bg=c["overlay"], fg=c["text"], activebackground=c["hover"],
                  command=dlg.destroy, **btn).pack(side=tk.LEFT)
        nav = tk.Frame(footer, bg=bg)
        prev_btn = tk.Button(nav, text="◄", bg=c["overlay"], fg=c["text"], activebackground=c["hover"],
                             command=lambda: go(-1), **btn)
        next_btn = tk.Button(nav, text="►", bg=c["overlay"], fg=c["text"], activebackground=c["hover"],
                             command=lambda: go(1), **btn)
        prev_btn.pack(side=tk.LEFT, padx=(0, 4))
        next_btn.pack(side=tk.LEFT)
        if pages > 1:
            nav.pack(side=tk.RIGHT, padx=(0, 12))

        def selected():
            return by_key.get(var.get())

        def on_select(*_):
            n = selected()
            ok.config(state=tk.NORMAL if (n is not None and n.get("running")) else tk.DISABLED)

        def choose(*_):
            n = selected()
            if n is None or not n.get("running"):
                return
            dlg.destroy()
            on_pick(n)

        def draw():
            for w in body.winfo_children():
                w.destroy()
            page = state["page"]
            page_lbl.config(text=t("sp_pick_page", page=page + 1, pages=pages) if pages > 1 else "")
            prev_btn.config(state=tk.NORMAL if page > 0 else tk.DISABLED)
            next_btn.config(state=tk.NORMAL if page < pages - 1 else tk.DISABLED)
            start = page * PICK_PAGE
            for k, n in list(by_key.items())[start:start + PICK_PAGE]:
                sid = n.get("sid") or ""
                ip, country = n.get("ip", "") or "", n.get("country", "") or ""
                running = bool(n.get("running"))
                desc = " · ".join(x for x in (
                    f":{host_api.node_port(n)}", t("sp_pick_running") if running else t("sp_pick_stopped"),
                    ip, "" if country in ("", "Unknown") else country) if x)
                rb = tk.Radiobutton(
                    body, text=f" {sid} · {node_name(n)}" if sid else f" {node_name(n)}",
                    variable=var, value=k, command=on_select, font=("Segoe UI", 10, "bold"),
                    fg=c["text"], bg=bg, selectcolor=c["card"], activebackground=bg, activeforeground=c["blue"],
                    disabledforeground=c["subtext"], state=tk.NORMAL if running else tk.DISABLED)
                rb.pack(anchor="w")
                lbl = tk.Label(body, text=desc, font=("Segoe UI", 8), fg=c["subtext"], bg=bg,
                               wraplength=460, justify=tk.LEFT)
                lbl.pack(anchor="w", padx=(26, 0), pady=(0, 4))
                if running:
                    for w in (rb, lbl):
                        w.bind("<Double-Button-1>", lambda e, key=k: (var.set(key), on_select(), choose()))
            dlg.geometry("")

        def go(step):
            state["page"] = min(max(0, state["page"] + step), pages - 1)
            draw()

        ok.config(command=choose)
        dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        dlg.bind("<Return>", choose)
        draw()
        dlg.sp_var, dlg.sp_ok, dlg.sp_rows, dlg.sp_choose, dlg.sp_on_select = var, ok, by_key, choose, on_select
        dlg.sp_go, dlg.sp_nav, dlg.sp_page_label, dlg.sp_body = go, nav, page_lbl, body
        parent.sp_picker = dlg
        if self.show:
            self._place(dlg, parent if parent is self.root else self.master())
            dlg.grab_set()
            dlg.focus_force()
        self.last["picker"] = dlg
        return dlg

    # ── tails of deleted profiles (gui Options -> Advanced 10790-10882, now the mod's own window) ──
    def open_tails(self):
        tk = self.tk
        from tkinter import scrolledtext
        c = self.c
        if self.tails_win is not None:
            try:
                if self.tails_win.winfo_exists():
                    self.refresh_tails()
                    if self.show:
                        self.tails_win.deiconify()
                        self.tails_win.lift()
                    return self.tails_win
            except tk.TclError:
                pass
        family = "Segoe UI"
        master = self.master()
        win = tk.Toplevel(master)
        if not self.show:
            win.withdraw()
        win.title(f"🧹 {t('tails_title')}")
        win.configure(bg=c["card"])
        tk.Label(win, text=f"  🧹 {t('tails_title')}", font=(family, 10, "bold"), fg=c["text"], bg=c["card"]
                 ).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(win, text=t("tails_desc"), font=(family, 8), fg=c["subtext"], bg=c["card"], wraplength=700,
                 justify=tk.LEFT).pack(anchor="w", padx=24, pady=(0, 6))
        win.status = tk.Label(win, text="", font=(family, 9), fg=c["text"], bg=c["card"], justify=tk.LEFT, anchor="w")
        win.status.pack(fill=tk.X, padx=24)
        row = tk.Frame(win, bg=c["card"])
        row.pack(fill=tk.X, padx=24, pady=(6, 4))
        btn = dict(font=(family, 9, "bold"), relief=tk.FLAT, padx=10, pady=3, cursor="hand2")
        win.check_btn = tk.Button(row, text=t("tails_check"), bg=MAC["dark_btn"], fg=c["blue"],
                                  activebackground=MAC["dark_btn_hi"], activeforeground=c["blue"],
                                  highlightthickness=1, highlightbackground=c["blue"],
                                  command=self.tails_recheck, **btn)
        win.check_btn.pack(side=tk.LEFT)
        tk.Button(row, text=t("tails_open_log"), bg=c["overlay"], fg=c["text"], activebackground=c["hover"],
                  command=self.open_tails_log, **btn).pack(side=tk.LEFT, padx=(6, 0))
        tk.Label(win, text=t("tails_log_title", path=profile_tails.TAILS_LOG), font=(family, 8, "bold"),
                 fg=c["subtext"], bg=c["card"], anchor="w").pack(fill=tk.X, padx=24, pady=(6, 2))
        win.log_text = scrolledtext.ScrolledText(win, height=8, width=100, wrap=tk.WORD, font=("Consolas", 8),
                                                 bg=c["surface"], fg=c["text"], relief=tk.FLAT, borderwidth=0)
        win.log_text.pack(fill=tk.BOTH, expand=True, padx=24)
        tk.Label(win, text=t("tails_prompt_title"), font=(family, 8, "bold"), fg=c["subtext"], bg=c["card"],
                 anchor="w").pack(fill=tk.X, padx=24, pady=(8, 2))
        win.prompt_text = scrolledtext.ScrolledText(win, height=8, width=100, wrap=tk.WORD, font=("Consolas", 8),
                                                    bg=c["surface"], fg=c["text"], relief=tk.FLAT, borderwidth=0)
        win.prompt_text.pack(fill=tk.BOTH, expand=True, padx=24)
        prow = tk.Frame(win, bg=c["card"])
        prow.pack(fill=tk.X, padx=24, pady=(6, 12))
        win.copy_btn = tk.Button(prow, text=t("tails_copy_prompt"), bg=MAC["accent"], fg="#ffffff",
                                 activebackground=MAC["accent"], command=self.copy_tails_prompt, **btn)
        win.copy_btn.pack(side=tk.RIGHT)
        tk.Button(prow, text=t("sp_repin_close"), bg=c["overlay"], fg=c["text"], activebackground=c["hover"],
                  command=win.destroy, **btn).pack(side=tk.LEFT)
        self.tails_win = win
        self.refresh_tails()
        if self.show:
            self._place(win, master)
            win.lift()
            win.focus_force()
        return win

    def refresh_tails(self) -> None:
        """Locked numbers, the tail of the log and the cleanup prompt in the tails window (if open)."""
        tk = self.tk
        win = self.tails_win
        try:
            if win is None or not win.winfo_exists():
                return
        except tk.TclError:
            return
        data, _ = self.store.read()
        retired = list(data.get("retired") or [])
        busy = self.store.tails_busy()
        lines = []
        for r in retired:
            state = t("tails_state_checking") if int(r["id"]) in busy else t(f"tails_state_{r.get('state', 'stuck')}")
            lines.append(t("tails_line", id=r["id"], state=state, n=len(r.get("tails") or [])))
        win.status.config(text="\n".join(lines) or t("tails_none"), fg=self.c["text"] if lines else self.c["green"])
        for widget, text in ((win.log_text, profile_tails.read_log() or t("tails_log_empty")),
                             (win.prompt_text, profile_tails.cleanup_prompt(retired))):
            widget.config(state=tk.NORMAL)
            widget.delete("1.0", tk.END)
            widget.insert("1.0", text)
            widget.config(state=tk.DISABLED)
        win.log_text.see(tk.END)

    def tails_recheck(self) -> None:
        self.bg(self.store.tails_recheck_all)
        self.refresh_tails()

    def open_tails_log(self) -> None:
        from tkinter import messagebox
        path = profile_tails.TAILS_LOG
        if not path.exists():
            if self.show:
                messagebox.showinfo(t("tails_title"), t("tails_log_empty"), parent=self.tails_win or self.master())
            return
        try:
            os.startfile(str(path))
        except OSError as e:
            if self.show:
                messagebox.showerror(t("tails_title"), str(e), parent=self.tails_win or self.master())

    def copy_tails_prompt(self) -> None:
        data, _ = self.store.read()
        text = profile_tails.cleanup_prompt(list(data.get("retired") or []))
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        if self.tails_win is not None:
            try:
                self.tails_win.copy_btn.config(text=t("tails_prompt_copied"))
            except self.tk.TclError:
                pass
        self.log("🧹 tails cleanup prompt copied")
