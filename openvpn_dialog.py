"""OpenVPN profile editor for a proxy tab: import .ovpn, attach certificates/keys, credentials.

Everything is folded into one self-contained client.ovpn under instances/openvpn/<id>/
(vless2socks.openvpn.build_profile), so the running tunnel never depends on the files
the user picked staying where they were.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import tkinter as tk
import tkinter.filedialog as fd
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable, Optional

from entry_clipboard import attach_clipboard_and_context_menu, clipboard_text
from i18n import t
from vless2socks.openvpn import OpenVPNError, build_profile, find_openvpn, parse_ovpn
from vless2socks.url import OpenVPNServer, parse_openvpn_url

#: (tag in .ovpn, i18n label key, file dialog patterns)
CERT_ROWS = (
    ("ca", "ovpn_ca", "*.crt *.pem *.cer"),
    ("cert", "ovpn_cert", "*.crt *.pem *.cer"),
    ("key", "ovpn_key", "*.key *.pem"),
    ("pkcs12", "ovpn_pkcs12", "*.p12 *.pfx"),
    ("tls-auth", "ovpn_tls_auth", "*.key"),
    ("tls-crypt", "ovpn_tls_crypt", "*.key"),
    ("tls-crypt-v2", "ovpn_tls_crypt_v2", "*.key"),
)


def profile_dir(root: Path, instance_id) -> Path:
    return root / "instances" / "openvpn" / str(instance_id)


def summary(url: str) -> str:
    """One line for the proxy tab card."""
    if not url.lower().startswith(("openvpn://", "ovpn://")):
        return t("openvpn_not_configured")
    try:
        srv = parse_openvpn_url(url)
    except Exception:
        return url
    name = f"[{srv.remark}] " if srv.remark else ""
    via = f" • {t('ovpn_via_short')} {srv.via}" if srv.via else ""
    return f"{name}{srv.address}:{srv.port}/{srv.proto} (OpenVPN{via})"


def open_openvpn_dialog(app: tk.Misc, C: dict[str, str], cfg: dict, dest_dir: Path,
                        on_save: Callable[[OpenVPNServer], None]) -> None:
    url = str(cfg.get("url", "")).strip()
    current: Optional[OpenVPNServer] = None
    if url.lower().startswith(("openvpn://", "ovpn://")):
        try:
            current = parse_openvpn_url(url)
        except Exception:
            current = None

    init_text, init_user, init_pass, init_keypass = "", "", "", ""
    if current and Path(current.profile).is_file():
        prof = Path(current.profile)
        init_text = prof.read_text(encoding="utf-8", errors="replace")
        auth = prof.parent / "auth.txt"
        if auth.is_file():
            lines = auth.read_text(encoding="utf-8").splitlines() + ["", ""]
            init_user, init_pass = lines[0], lines[1]
        askpass = prof.parent / "askpass.txt"
        if askpass.is_file():
            init_keypass = askpass.read_text(encoding="utf-8").strip()

    state = {"base_dir": None}
    files: dict[str, tk.StringVar] = {}

    W, H = 600, 720
    dlg = tk.Toplevel(app)
    dlg.title(t("dlg_openvpn_title"))
    dlg.geometry(f"{W}x{H}")
    dlg.minsize(520, 600)
    dlg.configure(bg=C["bg"])
    dlg.transient(app)
    dlg.grab_set()
    try:
        x = app.winfo_x() + (app.winfo_width() - W) // 2
        y = app.winfo_y() + (app.winfo_height() - H) // 2
        dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
    except Exception:
        pass

    # bottom bar first so it always stays visible; the groups scroll above it on small screens
    btns = tk.Frame(dlg, bg=C["bg"])
    btns.pack(side=tk.BOTTOM, fill=tk.X, padx=14, pady=10)
    status = tk.Frame(dlg, bg=C["bg"])
    status.pack(side=tk.BOTTOM, fill=tk.X, padx=14, pady=(6, 0))
    canvas = tk.Canvas(dlg, bg=C["bg"], highlightthickness=0)
    scroll = tk.Scrollbar(dlg, orient=tk.VERTICAL, command=canvas.yview)
    canvas.configure(yscrollcommand=scroll.set)
    scroll.pack(side=tk.RIGHT, fill=tk.Y)
    canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    body = tk.Frame(canvas, bg=C["bg"])
    body_win = canvas.create_window(0, 0, window=body, anchor="nw")
    body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(body_win, width=e.width))

    def on_wheel(event):
        if canvas.winfo_exists() and body.winfo_reqheight() > canvas.winfo_height():
            canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    dlg.bind_all("<MouseWheel>", on_wheel, add="+")
    dlg.bind("<Destroy>", lambda e: dlg.unbind_all("<MouseWheel>") if e.widget is dlg else None)

    def group(title: str) -> tk.LabelFrame:
        g = tk.LabelFrame(body, text=f" {title} ", font=("Segoe UI", 9, "bold"),
                          bg=C["bg"], fg=C["text"], bd=1, relief=tk.GROOVE)
        g.pack(fill=tk.X, padx=14, pady=(8, 2))
        g.columnconfigure(1, weight=1)
        return g

    def entry(parent, row: int, label: str, value: str = "", show: str = "", name: str = "") -> tk.Entry:
        tk.Label(parent, text=label, font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=row, column=0, sticky="w", padx=(10, 8), pady=3)
        e = tk.Entry(parent, font=("Consolas", 9), bg=C["overlay"], fg=C["text"], show=show, name=name or None,
                     insertbackground=C["text"], relief=tk.FLAT, borderwidth=4)
        e.grid(row=row, column=1, columnspan=3, sticky="ew", padx=(0, 10), pady=3)
        e.insert(0, value)
        attach_clipboard_and_context_menu(e, C)
        return e

    def small_button(parent, text: str, command, **grid) -> tk.Button:
        b = tk.Button(parent, text=text, font=("Segoe UI", 9), bg=C["overlay"], fg=C["text"],
                      activebackground=C["hover"], relief=tk.FLAT, padx=8, pady=2, command=command)
        b.grid(**grid)
        return b

    # ── Profile (.ovpn) ─────────────────────────────────────
    g_prof = group(t("grp_openvpn_profile"))
    bar = tk.Frame(g_prof, bg=C["bg"])
    bar.grid(row=0, column=0, columnspan=4, sticky="ew", padx=10, pady=(6, 2))
    info_lbl = tk.Label(g_prof, text="", font=("Consolas", 9), fg=C["blue"], bg=C["bg"], anchor="w", justify=tk.LEFT)
    info_lbl.grid(row=2, column=0, columnspan=4, sticky="ew", padx=10, pady=(0, 6))
    text_box = tk.Text(g_prof, height=6, font=("Consolas", 8), bg=C["overlay"], fg=C["text"],
                       insertbackground=C["text"], relief=tk.FLAT, wrap=tk.NONE, undo=True)
    text_box.grid(row=1, column=0, columnspan=4, sticky="ew", padx=10, pady=2)
    text_box.insert("1.0", init_text)

    def ovpn_text() -> str:
        return text_box.get("1.0", tk.END).strip()

    def refresh_info(*_):
        txt = ovpn_text()
        if not txt:
            info_lbl.config(text=t("ovpn_profile_empty"), fg=C["subtext"])
        else:
            info = parse_ovpn(txt)
            if info.remote:
                inl = ", ".join(sorted(info.inline)) or "—"
                auth = f" • {t('ovpn_needs_login')}" if info.auth_user_pass else ""
                info_lbl.config(text=f"{info.remote}:{info.port}/{info.proto} • {t('ovpn_inline')}: {inl}{auth}",
                                fg=C["blue"])
            else:
                info_lbl.config(text=t("ovpn_no_remote"), fg=C["red"])
        info = parse_ovpn(ovpn_text())
        for tag, lbl in inline_marks.items():
            lbl.config(text=t("ovpn_inline_mark") if tag in info.inline else
                       (info.files.get(tag, "") and f"→ {info.files[tag]}"))

    def load_file():
        path = fd.askopenfilename(parent=dlg, title=".ovpn",
                                  filetypes=[("OpenVPN (*.ovpn *.conf)", "*.ovpn *.conf"), ("All files", "*.*")])
        if not path:
            return
        text_box.delete("1.0", tk.END)
        text_box.insert("1.0", Path(path).read_text(encoding="utf-8", errors="replace"))
        state["base_dir"] = Path(path).parent
        if not name_ent.get().strip():
            name_ent.insert(0, Path(path).stem)
        refresh_info()

    def paste_clip():
        try:
            clip = clipboard_text(dlg)
        except tk.TclError:
            return
        text_box.delete("1.0", tk.END)
        text_box.insert("1.0", clip)
        refresh_info()

    tk.Button(bar, text=t("btn_ovpn_load"), font=("Segoe UI", 9, "bold"), bg=C["blue"], fg="#1e1e2e",
              activebackground=C["teal"], relief=tk.FLAT, padx=10, pady=3, command=load_file).pack(side=tk.LEFT)
    tk.Button(bar, text=t("btn_ovpn_paste"), font=("Segoe UI", 9), name="ovpn_paste", bg=C["overlay"], fg=C["text"],
              activebackground=C["hover"], relief=tk.FLAT, padx=10, pady=3, command=paste_clip).pack(side=tk.LEFT, padx=6)
    text_box.bind("<KeyRelease>", refresh_info)
    text_box.bind("<<Paste>>", lambda e: dlg.after(10, refresh_info))

    # ── Certificates & keys ─────────────────────────────────
    g_cert = group(t("grp_openvpn_certs"))
    inline_marks: dict[str, tk.Label] = {}
    for row, (tag, key, patterns) in enumerate(CERT_ROWS):
        tk.Label(g_cert, text=t(key), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=row, column=0, sticky="w", padx=(10, 8), pady=2)
        var = tk.StringVar()
        files[tag] = var
        e = tk.Entry(g_cert, textvariable=var, font=("Consolas", 8), bg=C["overlay"], fg=C["text"],
                     insertbackground=C["text"], relief=tk.FLAT, borderwidth=3)
        e.grid(row=row, column=1, sticky="ew", pady=2)
        attach_clipboard_and_context_menu(e, C)

        def pick(v=var, p=patterns, k=key):
            path = fd.askopenfilename(parent=dlg, title=t(k), filetypes=[(t(k), p), ("All files", "*.*")])
            if path:
                v.set(path)

        small_button(g_cert, "…", pick, row=row, column=2, padx=4, pady=2)
        mark = tk.Label(g_cert, text="", font=("Segoe UI", 8), fg=C["green"], bg=C["bg"], width=12, anchor="w")
        mark.grid(row=row, column=3, sticky="w", padx=(0, 8))
        inline_marks[tag] = mark
    kd_row = len(CERT_ROWS)
    tk.Label(g_cert, text=t("ovpn_key_direction"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
        row=kd_row, column=0, sticky="w", padx=(10, 8), pady=(2, 6))
    kd_var = tk.StringVar(value="1")
    ttk.Combobox(g_cert, textvariable=kd_var, values=("", "0", "1"), width=5, state="readonly").grid(
        row=kd_row, column=1, sticky="w", pady=(2, 6))

    # ── Credentials ─────────────────────────────────────────
    g_auth = group(t("grp_openvpn_auth"))
    user_ent = entry(g_auth, 0, t("ovpn_username"), init_user, name="ovpn_user")
    pass_ent = entry(g_auth, 1, t("ovpn_password"), init_pass, show="•", name="ovpn_pass")
    keypass_ent = entry(g_auth, 2, t("ovpn_key_password"), init_keypass, show="•", name="ovpn_keypass")

    # ── Connection ──────────────────────────────────────────
    g_conn = group(t("grp_openvpn_conn"))
    name_ent = entry(g_conn, 0, t("ovpn_name"), (current.remark if current else "") or str(cfg.get("name", "")),
                     name="ovpn_name")
    via_ent = entry(g_conn, 1, t("ovpn_via"), current.via if current else "", name="ovpn_via")
    tk.Label(g_conn, text=t("ovpn_via_hint"), font=("Segoe UI", 8), fg=C["subtext"], bg=C["bg"],
             wraplength=W - 60, justify=tk.LEFT).grid(row=2, column=0, columnspan=4, sticky="w", padx=10, pady=(0, 6))

    # ── OpenVPN status ──────────────────────────────────────
    status_lbl = tk.Label(status, text="", font=("Segoe UI", 9), bg=C["bg"], anchor="w")
    status_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
    install_btn = tk.Button(status, text=t("btn_ovpn_install"), font=("Segoe UI", 9, "bold"), bg=C["green"],
                            fg="#1e1e2e", relief=tk.FLAT, padx=10, pady=2)

    def show_status():
        exe = find_openvpn()
        if exe:
            status_lbl.config(text=f"✅ {t('ovpn_installed')}: {exe}", fg=C["green"])
            install_btn.pack_forget()
        else:
            status_lbl.config(text=f"⚠️ {t('ovpn_missing')}", fg=C["yellow"])
            install_btn.pack(side=tk.RIGHT)

    def install():
        install_btn.config(state=tk.DISABLED, text=t("ovpn_installing"))

        def work():
            try:
                subprocess.run(["winget", "install", "--id", "OpenVPNTechnologies.OpenVPN", "-e", "--silent",
                                "--accept-package-agreements", "--accept-source-agreements"],
                               capture_output=True, timeout=900,
                               creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
            except Exception:
                pass
            dlg.after(0, lambda: (install_btn.config(state=tk.NORMAL, text=t("btn_ovpn_install")), show_status())
                      if dlg.winfo_exists() else None)

        threading.Thread(target=work, daemon=True).start()

    install_btn.config(command=install)
    show_status()

    # ── Buttons ─────────────────────────────────────────────

    def save():
        txt = ovpn_text()
        if not txt:
            messagebox.showwarning("OpenVPN", t("ovpn_profile_empty"), parent=dlg)
            return
        attachments = {tag: Path(v.get().strip()) for tag, v in files.items() if v.get().strip()}
        try:
            prof = build_profile(
                txt, dest_dir,
                attachments=attachments,
                base_dir=state["base_dir"] or (Path(current.profile).parent if current else None),
                username=user_ent.get().strip(),
                password=pass_ent.get(),
                key_password=keypass_ent.get(),
                key_direction=kd_var.get() if "tls-auth" in attachments else "",
            )
            info = parse_ovpn(prof.read_text(encoding="utf-8"))
            if info.auth_user_pass and not user_ent.get().strip():
                raise OpenVPNError(t("ovpn_needs_login_err"))
            srv = OpenVPNServer(address=info.remote, port=info.port, proto=info.proto, profile=str(prof),
                                remark=name_ent.get().strip(), via=via_ent.get().strip())
        except Exception as exc:
            messagebox.showerror("OpenVPN", f"{t('msg_invalid_conf')}:\n{exc}", parent=dlg)
            return
        dlg.destroy()
        on_save(srv)

    tk.Button(btns, text=t("btn_ovpn_save"), font=("Segoe UI", 10, "bold"), name="ovpn_save", bg=C["green"], fg="#1e1e2e",
              activebackground=C["teal"], relief=tk.FLAT, padx=16, pady=5, command=save).pack(side=tk.RIGHT)
    tk.Button(btns, text=t("btn_cancel"), font=("Segoe UI", 10), bg=C["overlay"], fg=C["text"],
              activebackground=C["hover"], relief=tk.FLAT, padx=16, pady=5, command=dlg.destroy).pack(side=tk.RIGHT, padx=8)
    dlg.bind("<Escape>", lambda e: dlg.destroy())
    refresh_info()
    # height follows the content (fonts/DPI differ), capped by the screen
    dlg.update_idletasks()
    h = min(body.winfo_reqheight() + btns.winfo_reqheight() + status.winfo_reqheight() + 40,
            dlg.winfo_screenheight() - 80)
    dlg.geometry(f"{W}x{h}")
