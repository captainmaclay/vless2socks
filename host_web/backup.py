"""host_web: the Backup tab (gui.py _build_backup_tab and its handlers, backup_manager.py) without dialogs.

The backup password never leaves the host: replies carry `has_password` and its SHA-256 fingerprint only
(SPEC.md 2.7). Restore and factory reset are danger ops (token, SPEC.md 2.6); the wipe also wants
args.confirm == "DELETE". When the Tk tab is built its widgets are kept in step (guarded with hasattr).
"""

from __future__ import annotations

from pathlib import Path

from host_web import WebError, op

BAD_PWD = "Не удалось расшифровать файл. Неверный мастер-пароль или файл повреждён."
EMPTY_PWD = "Введите пароль перед сохранением"
NEED_PWD = "Нет сохранённого мастер-пароля: введите пароль"


def _bm():
    import backup_manager
    return backup_manager


def _sm():
    import settings_manager
    return settings_manager


def _on_tk(app, fn) -> None:
    """Run fn() on the Tk thread and wait (from an IPC thread); directly when there is no Tk loop (tests)."""
    if hasattr(app, "_ipc_on_gui"):
        box: dict = {}

        def run() -> str:
            try:
                fn()
            except Exception as e:                  # noqa: BLE001 - reported to the caller
                box["err"] = e
            return ""
        app._ipc_on_gui(run)
        if "err" in box:
            raise box["err"]
    else:
        fn()


def _later(app, fn) -> None:
    """Fire-and-forget on the Tk thread (refresh of built Tk widgets)."""
    try:
        app.after(0, fn)
    except Exception:
        try:
            fn()
        except Exception:
            pass


def _interval(raw) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 24.0


def _state() -> dict:
    bm, sm = _bm(), _sm()
    pwd = bm.load_backup_password()
    return {
        "dir": str(sm.get_setting("backup_dir", str(bm.DEFAULT_BACKUP_DIR))),
        "default_dir": str(bm.DEFAULT_BACKUP_DIR),
        "auto_enabled": bool(sm.get_setting("auto_backup_enabled", False)),
        "interval_hours": _interval(sm.get_setting("backup_interval_hours", 24)),
        "last_backup_time": str(sm.get_setting("last_backup_time", "-") or "-"),
        "has_password": bool(pwd),
        "fingerprint": bm.compute_password_fingerprint(pwd),
    }


def _dir_arg(args: dict) -> str:
    d = str(args.get("dir") or "").strip()
    return d or _state()["dir"]


def _tk_refresh_list(app) -> None:
    def go():
        if hasattr(app, "backup_list_container"):
            try:
                app._render_available_backups()
            except Exception:
                pass
    _later(app, go)


def _password(args: dict) -> str:
    pwd = str(args.get("password") or "").strip()
    if not pwd:
        pwd = _bm().load_backup_password()
    if not pwd:
        raise WebError(NEED_PWD, "need_password")
    return pwd


@op("backup.get", tk=False)
def backup_get(app, args: dict) -> dict:
    return _state()


@op("backup.set")
def backup_set(app, args: dict) -> dict:
    """{dir?, auto_enabled?, interval_hours?} -> settings.json (as the Tk widgets do) + the built Tk widgets."""
    sm, bm = _sm(), _bm()
    if "interval_hours" in args:
        try:
            hours = float(args["interval_hours"])
        except (TypeError, ValueError):
            raise WebError("Интервал - число часов больше 0", "bad_args")
        if not hours > 0 or hours > 24 * 365:
            raise WebError("Интервал - число часов больше 0", "bad_args")
    if "dir" in args:
        d = str(args.get("dir") or "").strip()
        if not d:
            raise WebError("Укажите папку для бэкапов", "bad_args")
        bm.set_backup_dir(d)
        if hasattr(app, "backup_dir_entry"):
            try:
                app.backup_dir_entry.delete(0, "end")
                app.backup_dir_entry.insert(0, d)
            except Exception:
                pass
        _tk_refresh_list(app)
    if "auto_enabled" in args:
        v = bool(args["auto_enabled"])
        sm.set_setting("auto_backup_enabled", v)
        if hasattr(app, "auto_backup_var"):
            try:
                app.auto_backup_var.set(v)
            except Exception:
                pass
    if "interval_hours" in args:
        h = float(args["interval_hours"])
        value = int(h) if h == int(h) else h
        sm.set_setting("backup_interval_hours", value)
        if hasattr(app, "backup_interval_entry"):
            try:
                app.backup_interval_entry.delete(0, "end")
                app.backup_interval_entry.insert(0, str(value))
            except Exception:
                pass
    return _state()


@op("backup.set_password")
def backup_set_password(app, args: dict) -> dict:
    """_save_master_pwd: .env + settings.json. Never echoes the password."""
    bm = _bm()
    pwd = str(args.get("password") or "").strip()
    if not pwd:
        raise WebError(EMPTY_PWD, "bad_args")
    bm.save_backup_password(pwd)
    if hasattr(app, "backup_pwd_entry"):
        try:
            app.backup_pwd_entry.delete(0, "end")
            app.backup_pwd_entry.insert(0, pwd)
            app._on_pwd_key()
        except Exception:
            pass
    st = _state()
    return {"has_password": st["has_password"], "fingerprint": st["fingerprint"]}


@op("backup.list", tk=False)
def backup_list(app, args: dict) -> dict:
    d = _dir_arg(args)
    items = [{"filename": b["filename"], "path": b["filepath"], "size_kb": b["size_kb"], "modified": b["modified"]}
             for b in _bm().list_backups_in_dir(d)]
    return {"dir": d, "items": items}


@op("backup.export", tk=False)
def backup_export(app, args: dict) -> dict:
    """_export_backup: save_all on the Tk thread, then encrypt here (PBKDF2 must not freeze the window)."""
    bm = _bm()
    pwd = _password(args)
    d = _dir_arg(args)
    _on_tk(app, app.save_all)
    try:
        out = bm.export_encrypted_backup(pwd, dest_dir=Path(d))
    except OSError as e:
        raise WebError(f"Экспорт не удался: {e}", "io")
    _tk_refresh_list(app)

    def lbl():
        if hasattr(app, "last_backup_time_lbl"):
            try:
                from i18n import t
                app.last_backup_time_lbl.config(text=t("lbl_last_backup_time", time=_state()["last_backup_time"]))
            except Exception:
                pass
    _later(app, lbl)
    return {"path": str(out), "filename": Path(out).name, "last_backup_time": _state()["last_backup_time"]}


def _reload_after_restore(app) -> list:
    """The host part of gui.py _restore_specific_backup after the files are back (no messagebox)."""
    import settings_manager
    warnings = []

    def step(name, fn):
        try:
            fn()
        except Exception as e:                      # noqa: BLE001 - one failed refresh must not hide the rest
            warnings.append(f"{name}: {e}")

    step("stop_all", app.stop_all)
    step("load", app._load_saved_data)
    app.current_page = 0
    for var, key, default in (("force_restart_var", "force_restart", True), ("auto_reconnect_var", "auto_reconnect", True),
                              ("start_tray_var", "start_minimized_tray", False),
                              ("launch_at_startup_var", "launch_at_startup", False)):
        if hasattr(app, var):
            step(var, lambda v=var, k=key, d=default: getattr(app, v).set(bool(settings_manager.get_setting(k, d))))
    if hasattr(app, "start_port_var"):
        def sp():
            import subscriptions
            app.start_port_var.set(str(subscriptions.get_start_port()))
        step("start_port", sp)

    def auto():
        import autostart
        autostart.sync_from_settings()
    step("autostart", auto)
    step("tray", app._tray_refresh_menu)

    def tg():
        settings_manager.set_setting("telegram_proxy_port_migrated", True)
        port = settings_manager.get_telegram_proxy_port()
        if hasattr(app, "tg_port_entry"):
            try:
                app.tg_port_entry.delete(0, "end")
                app.tg_port_entry.insert(0, str(port))
            except Exception:
                pass
        app.apply_telegram_port(port)
    step("telegram", tg)

    def lang():
        from i18n import get_current_language
        restored = settings_manager.get_setting("language", get_current_language())
        if restored != get_current_language():
            app.after_idle(lambda lg=restored: app._apply_language(lg))
    step("language", lang)
    step("tabs", app.refresh_current_page_tabs)
    step("groups", app.on_groups_changed)
    step("header", app._update_header_stats)
    step("mods", lambda: app._mod_event("backup_restored", {}))
    _tk_refresh_list(app)
    return warnings


@op("backup.restore", danger=True)
def backup_restore(app, args: dict) -> dict:
    """{path, password?} (no password - the saved one) -> {count}. Stops every proxy and reloads the host."""
    bm = _bm()
    path = str(args.get("path") or "").strip()
    if not path:
        raise WebError("Укажите файл .hbak", "bad_args")
    if not Path(path).is_file():
        raise WebError(f"Файл не найден: {path}", "not_found")
    pwd = _password(args)
    try:
        count = bm.restore_encrypted_backup(path, pwd)
    except (ValueError, OSError, KeyError) as e:
        raise WebError(f"{BAD_PWD} ({e})", "bad_password")
    except Exception as e:                          # zipfile.BadZipFile and the like
        raise WebError(f"{BAD_PWD} ({e})", "bad_password")
    warnings = _reload_after_restore(app)
    return {"count": int(count), "warnings": warnings}


@op("backup.wipe", danger=True)
def backup_wipe(app, args: dict) -> dict:
    """_danger_wipe_all: confirm == "DELETE" (typed by the user), stop all, one System Proxy, password cleared."""
    if str(args.get("confirm") or "") != "DELETE":
        raise WebError("Для сброса введите слово DELETE", "bad_args")
    bm = _bm()
    bm.wipe_all_sensitive_data(stop_all_callback=app.stop_all)
    for name in ("_load_saved_data", "refresh_current_page_tabs", "refresh_overview", "_update_header_stats"):
        try:
            getattr(app, name)()
            if name == "_load_saved_data":
                app.current_page = 0
        except Exception:
            pass
    if hasattr(app, "backup_pwd_entry"):
        try:
            app.backup_pwd_entry.delete(0, "end")
            app.fp_label.config(text="—")
        except Exception:
            pass
    _tk_refresh_list(app)
    return {"wiped": True, **_state()}

