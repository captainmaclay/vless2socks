# vless2socks — Detailed Module Documentation

> Complete technical reference for every module, class, and function in the project.  
> Use this document to navigate the codebase quickly.

---

## Table of Contents

1. [Architecture Overview](#architecture-overview)
2. [Entry Points](#entry-points)
3. [GUI Layer](#gui-layer)
4. [Support Modules](#support-modules)
5. [Core Library (vless2socks/)](#core-library-vless2socks)
6. [Xray Integration (vless2socks/xray/)](#xray-integration-vless2socksxray)
7. [Tools](#tools)
8. [Configuration Files](#configuration-files)
9. [Batch Launchers](#batch-launchers)
10. [Data Flow Diagrams](#data-flow-diagrams)
11. [Моды (mods)](#моды-mods)

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────┐
│                    User Interface                        │
│  ┌──────────┐   ┌──────────────┐   ┌──────────────┐    │
│  │  gui.py  │   │ tray_widget  │   │  main.py     │    │
│  │  (GUI)   │   │ (Tray Icon)  │   │  (CLI)       │    │
│  └────┬─────┘   └──────┬───────┘   └──────┬───────┘    │
│       │                │                   │            │
├───────┼────────────────┼───────────────────┼────────────┤
│       │         Support Modules            │            │
│  ┌────┴─────┐  ┌──────┴──────┐  ┌─────────┴────────┐  │
│  │settings  │  │backup_mgr   │  │  i18n.py         │  │
│  │_manager  │  │  (.hbak)    │  │  (EN/RU)         │  │
│  └──────────┘  └─────────────┘  └──────────────────┘  │
│                    │                                    │
│  ┌─────────────────┴────────────────────────────┐      │
│  │               geo_ip.py                       │      │
│  │  (Country detection & live lookup)            │      │
│  └───────────────────────────────────────────────┘      │
│                                                          │
├──────────────────────────────────────────────────────────┤
│                  Core Library (vless2socks/)              │
│  ┌────────┐ ┌───────┐ ┌──────────┐ ┌──────────────┐    │
│  │config  │ │ url   │ │ backend  │ │  socks5      │    │
│  │.py     │ │.py    │ │ .py      │ │  server      │    │
│  └────────┘ └───────┘ └──────────┘ └──────────────┘    │
│  ┌────────┐ ┌───────┐ ┌──────────┐ ┌──────────────┐    │
│  │protocol│ │vless  │ │transport │ │  relay       │    │
│  │.py     │ │.py    │ │.py       │ │  .py         │    │
│  └────────┘ └───────┘ └──────────┘ └──────────────┘    │
│  ┌────────┐ ┌───────┐ ┌──────────┐ ┌──────────────┐    │
│  │doctor  │ │self   │ │ipcheck   │ │socks_client  │    │
│  │.py     │ │test.py│ │.py       │ │.py           │    │
│  └────────┘ └───────┘ └──────────┘ └──────────────┘    │
│                                                          │
│  ┌──────────────── xray/ ──────────────────────────┐    │
│  │  binary.py  │ config_builder.py │  runner.py    │    │
│  └─────────────┴───────────────────┴───────────────┘    │
└──────────────────────────────────────────────────────────┘
```

---

## Entry Points

### `main.py` — CLI Entry Point

**Purpose**: Command-line interface for running a single SOCKS5 proxy over VLESS.

**Size**: ~420 lines

**Key Functions**:

| Function | Lines | Description |
|----------|-------|-------------|
| `build_parser()` | 33–101 | Builds `argparse.ArgumentParser` with all CLI flags |
| `main(argv)` | 357–416 | Main entry point: parses args, loads config, dispatches to handler |
| `run_server(config)` | 145–156 | Resolves backend (Python/Xray) and starts persistent SOCKS5 server |
| `_run_with_python(config)` | 159–189 | Starts pure Python SOCKS5 server with signal handling |
| `_run_with_xray(config, choice)` | 192–226 | Starts Xray-core subprocess with supervisor coroutine |
| `run_test(config, probe)` | 229–251 | Tests tunnel connectivity and exits |
| `run_ip_check(config, service)` | 305–345 | Compares direct IP vs. tunnel exit IP |
| `run_doctor(config, probe)` | 348–354 | Runs multi-step diagnostics (DNS, TCP, TLS, VLESS, HTTP, UDP) |
| `_parse_probe(value)` | 104–113 | Parses `HOST[:PORT][/PATH]` probe URL |
| `_write_template(path)` | 116–128 | Writes default `config.json` template |
| `running_proxy(config, choice)` | 276–302 | Async context manager: start proxy → yield → stop |

**CLI Flags**:
- `-c / --config FILE` — path to config.json
- `-u / --url VLESS_URL` — direct VLESS link
- `-l / --listen HOST:PORT` — SOCKS5 listen address
- `--username / --password` — SOCKS5 authentication
- `--backend auto|python|xray` — engine selection
- `--test` — test tunnel and exit
- `--doctor` — detailed step-by-step diagnostics
- `--ip` — direct vs. tunnel IP comparison
- `--init-config FILE` — write config template
- `--print-xray-config` — show generated Xray config (redacted)

---

## GUI Layer

### `gui.py` — Multi-Proxy GUI Application

**Purpose**: Full-featured Tkinter desktop application for managing unlimited SOCKS5 proxies.

**Size**: ~1954 lines

**Color Theme**: Catppuccin Mocha palette (dark theme)

#### Utility Functions (lines 78–217)

| Function | Description |
|----------|-------------|
| `is_port_free(port, host)` | Check if TCP port is available for binding |
| `is_port_alive(host, port, timeout)` | Check if something responds on a port |
| `find_free_port(start, host, exclude)` | Scan for first available port starting from `start` |
| `kill_processes_on_port(port, current_pid)` | Windows-specific: use `netstat` + `taskkill` to free a port |
| `extract_server_name(url)` | Extract human-readable name from VLESS URL (remark or hostname) |
| `load_base_config()` | Load `config.json` as template |
| `load_instances()` | Load array from `instances.json` |
| `save_instances(instances)` | Save array to `instances.json` |
| `make_tray_icon(color)` | Generate PIL icon image for system tray |
| `attach_clipboard_and_context_menu(widget)` | Enable Ctrl+C/V/X/A and right-click menu on Entry widgets (supports Russian keyboard layout) |

#### `ProxyInstance` Class (lines 332–880)

Each `ProxyInstance` manages one SOCKS5 tunnel subprocess.

**Constructor** (`__init__`):
- Receives: parent `VlessApp`, config dict, global instance ID
- Creates: per-instance config file (`instances/.instance_N.json`)
- Initializes: geo info from URL, empty UI references, reconnect state

**Lifecycle Methods**:

| Method | Description |
|--------|-------------|
| `start()` | Write instance config → optionally force-free port → launch `main.py` subprocess → start reader and watcher threads |
| `stop()` | Set `_manual_stop`, cancel reconnect, terminate subprocess, update UI |
| `toggle()` | Start if stopped, stop if running |
| `destroy()` | Cancel reconnect, kill subprocess, delete temp config file |
| `close_instance()` | Confirm dialog → stop → remove from instances list → rebuild tabs |

**Health & Monitoring**:

| Method | Description |
|--------|-------------|
| `poll_health()` | Called every 3s from main poll loop; TCP-probe the port; on first healthy, trigger geo lookup; on unexpected death, schedule reconnect |
| `_reader(proc)` | Background thread reading subprocess stdout line by line into `log_lines` deque |
| `_watcher(proc)` | Background thread waiting for subprocess exit; if unexpected, schedule reconnect |

**Auto-Reconnect**:

| Method | Description |
|--------|-------------|
| `_schedule_reconnect()` | Calculate delay from `reconnect_intervals` list, schedule `_do_reconnect` via `after()` |
| `_do_reconnect()` | Called by timer; starts proxy if not manually stopped |
| `_cancel_reconnect()` | Cancel pending `after()` timer |

**Geo-IP**:

| Method | Description |
|--------|-------------|
| `_init_geo_from_url()` | Extract country hint offline from VLESS URL fragment |
| `check_geo_now()` | Launch background geo lookup through SOCKS5 proxy → update card |
| `_on_geo_result(data)` | Thread-safe callback to update geo labels in UI |

**UI Building**:

| Method | Description |
|--------|-------------|
| `build_tab_ui(parent)` | Create complete Tkinter frame: status bar, geo card, network fields, VLESS URL field with eye toggle, log viewer, advanced accordion |
| `_toggle_url_visibility()` | Show/hide VLESS URL characters |
| `_copy_url_to_clipboard()` | Copy VLESS URL to clipboard with feedback |
| `_apply_free_port()` | Find next free port and update port entry |

#### `VlessApp(tk.Tk)` Class (lines ~880–1954)

Main application window inheriting from `tk.Tk`.

**Initialization** (`__init__`):
1. Load language preference
2. Create window with title, size (1180×820), dark theme
3. Build header bar with app title, badge, and account count
4. Build 5 navigation tabs (Overview, Proxies, Options, Backup, Localization)
5. Load saved instances data
6. Create `ProxyInstance` objects
7. Build all tab UIs
8. Start polling loop (3-second interval)
9. Configure tray minimize behavior
10. Optionally auto-start proxies

**Tab Builders**:

| Method | Tab | Description |
|--------|-----|-------------|
| `_build_overview_tab()` | 🏠 Overview | Dashboard grid with proxy cards, Start All / Stop All / Refresh Geo buttons |
| `_build_proxies_tab()` | 🛡️ Proxies | Paginated ttk.Notebook with proxy tabs + "New Proxy" button + pagination controls |
| `_build_options_tab()` | ⚙️ Options | 4 toggle checkboxes + reconnect interval editor |
| `_build_backup_tab()` | 💾 Backup | Password field, fingerprint, create/restore buttons, backup dir selector, auto-backup toggle, factory reset |
| `_build_localization_tab()` | 🌐 Localization | Language radio buttons (EN/RU) |

**Core Methods**:

| Method | Description |
|--------|-------------|
| `_poll_loop()` | Every 4 seconds housekeeping (auto-backup and more); starts the status sweep when its slot is due |
| `_start_status_sweep()` | Status sweep on its own steady cadence (`status_poll_interval_s`, default 5 s, 2..600): no overlapping sweeps, checks in a background pool, results applied in one batch via `after(0)`, every result recorded in `server_health`; idle proxies get `server_health.check_pool` (SYSTEM_PROFILE_SPEC.md 28) |
| `start_all()` | Start every proxy instance sequentially |
| `stop_all()` | Stop every proxy instance |
| `refresh_overview()` | Rebuild overview dashboard grid |
| `refresh_current_page_tabs()` | Rebuild proxy tabs for current pagination page |
| `_update_header_stats()` | Update "Accounts: N | Active: M" counter |
| `_navigate_page(direction)` | Pagination: switch page and rebuild tabs |
| `_add_new_proxy()` | Add blank proxy instance with next free port |

**Backup Methods**:

| Method | Description |
|--------|-------------|
| `_do_create_backup()` | Encrypt and export `.hbak` file |
| `_do_restore_backup()` | File picker → decrypt → restore |
| `_restore_specific_backup(path)` | Decrypt specific `.hbak` → reload all data |
| `_render_available_backups()` | Scan backup dir, show snapshot rows with Restore buttons |
| `_choose_backup_dir()` | Folder picker → persist in settings → rescan |
| `check_and_run_auto_backup()` | Check if auto-backup interval elapsed → create backup |

**Tray Methods**:

| Method | Description |
|--------|-------------|
| `_setup_tray()` | Create pystray.Icon with menu (Show/Exit) |
| `_hide_to_tray()` | Withdraw window + show tray icon |
| `_show_from_tray()` | Destroy tray icon + deiconify window |

**Factory Reset**:

| Method | Description |
|--------|-------------|
| `_danger_wipe_all()` | Confirm dialog → wipe all data via `backup_manager.wipe_all_sensitive_data()` → reload UI |

---

### `tray_widget.py` — Standalone System Tray Widget

**Purpose**: Lightweight tray-only interface for running a single proxy from `config.json` without the full GUI.

**Size**: ~419 lines

**Classes**:

#### `LogWindow`
Tkinter popup for viewing proxy logs.
- `show()` — open log window in new thread
- `_refresh()` — reload text from `deque`
- `_clear()` — clear log buffer

#### `VlessTrayApp`
Main tray application.
- `run()` — create pystray menu and start health check thread
- `_start_proxy()` — launch `main.py` as subprocess
- `_stop_proxy()` — terminate subprocess (SIGTERM → SIGKILL after 5s)
- `_health_loop()` — TCP probe every 5 seconds
- `_read_output(proc)` — read subprocess stderr for log
- `_watch_process(proc)` — detect unexpected process exit

**Tray Icons**: 4 generated PIL images (green ✓, red ×, yellow …, red !)

---

## Support Modules

### `settings_manager.py` — Persistent Settings

**Purpose**: Single source of truth for all persistent application preferences.

**Size**: ~100 lines

**Storage**: `settings.json` (JSON file in project root)

**Default Settings**:

| Key | Default | Type | Description |
|-----|---------|------|-------------|
| `language` | `"en"` | str | UI language |
| `force_port_takeover` | `true` | bool | Kill processes on busy ports |
| `autostart_proxies` | `true` | bool | Start proxies on app launch |
| `start_minimized_tray` | `false` | bool | Launch to system tray |
| `auto_reconnect` | `true` | bool | Auto-retry failed proxies |
| `reconnect_intervals` | `"10, 15, 30, 60, 120, 180, 30"` | str | Retry delays in seconds |
| `auto_backup_enabled` | `false` | bool | Periodic auto-backup |
| `backup_interval_hours` | `24` | int | Hours between auto-backups |
| `backup_dir` | `~/Documents/VlessBackups` | str | Backup destination folder |
| `last_backup_time` | `"-"` | str | ISO timestamp of last backup |
| `backup_password` | `""` | str | Master encryption password |

**Functions**:

| Function | Description |
|----------|-------------|
| `load_settings()` | Read settings.json, merge with defaults |
| `save_settings(settings)` | Write full dict to settings.json |
| `get_setting(key, default)` | Get single value |
| `set_setting(key, value)` | Update and persist single value |
| `parse_reconnect_intervals(raw_val)` | Parse comma-separated string into list of positive ints |

---

### `i18n.py` — Internationalization

**Purpose**: Bilingual translation system (English default, Russian).

**Size**: ~353 lines

**Mechanism**: Dictionary-based lookup with `t(key, **kwargs)` function. Supports `str.format()` interpolation.

**Functions**:

| Function | Description |
|----------|-------------|
| `t(key, **kwargs)` | Translate key to current language, format with kwargs |
| `get_current_language()` | Return `"en"` or `"ru"` |
| `set_language(lang)` | Switch active language |
| `load_language_preference()` | Read language from settings_manager |
| `save_language_preference(lang)` | Persist language choice |

**Translation Coverage**: ~150 keys covering all UI labels, button texts, status messages, error messages, tooltips, and dialog prompts.

---

### `backup_manager.py` — Encrypted Backup System

**Purpose**: AES-256-GCM encrypted backup and restore of all configuration data.

**Size**: ~346 lines

**Encryption Flow**:
```
Password → PBKDF2(salt, 600K iters) → 256-bit Key
                                          ↓
instances.json + config.json + settings.json + .env
         ↓ ZIP compress
    plaintext bytes
         ↓ AES-256-GCM(key, nonce)
    HBAK\x01 | salt(16) | nonce(12) | ciphertext
         ↓
    vless2socks_backup_YYYYMMDD_HHMMSS.hbak
```

**Key Functions**:

| Function | Description |
|----------|-------------|
| `export_encrypted_backup(password, dest_dir)` | Create `.hbak` file: ZIP → encrypt → write |
| `restore_encrypted_backup(hbak_file, password)` | Read `.hbak` → decrypt → unzip → overwrite configs |
| `create_backup_archive(extra_files=None)` | Pack config files into in-memory ZIP, plus the mods' `backup_files` (default `mod_host.backup_files()`, listed in the archive manifest as `mod_files`); restore extracts `manifest.mod_files ∪ mod_host.backup_files()` with a zip-slip check (MODS_CONTRACT.md "Stage 4") |
| `derive_key(password, salt)` | PBKDF2-HMAC-SHA256 key derivation |
| `compute_password_fingerprint(password)` | SHA-256 → first 16 hex chars formatted as `A1B2 C3D4 E5F6 7890` |
| `load_backup_password()` | Read from `.env` or settings.json |
| `save_backup_password(password)` | Write to `.env` and settings.json |
| `get_backup_dir()` | Get configured backup directory (create if missing) |
| `set_backup_dir(path_str)` | Persist backup directory choice |
| `list_backups_in_dir(target_dir)` | Scan folder for `.hbak` files → return sorted metadata list |
| `check_and_run_auto_backup()` | Check if interval elapsed → create backup if due |
| `wipe_all_sensitive_data(stop_all_callback)` | Factory reset: stop proxies, delete temp files, reset instances.json, clear password |

---

### `chrome_launch.py` — Chrome of a proxy / SystemProfile (SYSTEM_PROFILE_SPEC.md 19)

- The port is read at launch from vless2socks (`instances.json`; for a SystemProfile the mod reads its `pinned_port` with `system_profiles.port_of_profile`, moved to the mod in stage 4); Chrome instance `%LOCALAPPDATA%\Google\Chrome\Proxy<port>` with `--proxy-server=socks5://127.0.0.1:<port>` and WebRTC limited to proxied UDP.
- Before Chrome starts: `new_claude/verify_and_notify.py` (exit IP + toast; `--no-profile-gate` for plain proxies, `--profile N` for SystemProfiles). A failed check or a Chrome of the same instance already running with another port blocks the launch.
- `ensure_instance(port)`: `Chrome_Socket_<port>.bat` + "Chrome Socket <port>.lnk" if missing - the GUI calls it for every new proxy and on each "◎ Chrome" click. `bat_content(port)` is the only Chrome bat template; `--rewrite-bats` moves old bats to it (backup in `backups/`).
- GUI: button "◎ Chrome" on proxy cards (`open_chrome_for`, background thread); on SystemProfile cards it is the mod action `chrome` [pid] (the mod launches Chrome through `chrome_launch`). chrome_launch imports no mod module.

---

### `mods/profiles/profiles_console.py` — Пульт профилей (SYSTEM_PROFILE_SPEC.md 20; мод "profiles", см. "Моды (mods)")

- Separate process (own AppUserModelID `vless2socks.ProfilesConsole`: own taskbar button; own tray icon; `v2s.ico`), single instance on `127.0.0.1:10198`. Started by the main GUI's "🧩 Профили" tab / tray item (`open_console`), or `gui.py --profiles-console` in the exe.
- Compact vertical layouts S / M / L (`SIZES`), scrollable; settings `profiles_console_size`, `profiles_console_geometry`. The cross hides to the tray; "⌂ vless2socks" shows / starts the main window.
- Data (stage 4): its own store (`mods/profiles/store.py` over `system_profiles.json`, 2 s mtime watch) + the host's `NODE_LIST` (live node state); the host only relays `GET_SYSTEM_PROFILES` / `SP_*` to it (`IPC <line>`). Started with `--background` by the host at start (manifest `"service": true`): no window, tray only. Actions: `{L}_CLI` / `{L}_GUI` / `{L}_WSL_CLI` shortcuts and `chrome_launch` (IP check with the toast).
- Header in two lines (title + link; S / M / L, ⇅, ⌂). Geometry saved in logical px (`to_logical` / `to_screen`), default M 410x768.
- Rename (double click / ✎ -> `set_name`), "…" service names menu (`service_lines`), card drag and drop (`_drag_press/_motion/_release` -> `set_order`), ⇅ (`toggle_sort_default`, `sorted_rows`, `REFRESH` to the GUI). Since stage 4 the console writes the store itself (SPEC 21, 22).

### `service_names.py` — Service names Proxy-n / Profile-N (SYSTEM_PROFILE_SPEC.md 21)

- `ensure_proxy_sids(cfgs)`: every proxy cfg gets a unique permanent `sid` (`Proxy-<n>`); called on load and in `save_all`. `shown_name(name, sid)` - the user's name or the service name. `profile_sid(p)` -> `Profile-<id>` and `PROFILE_PREFIX` moved to `mods/profiles/system_profiles.py` (stage 4).
- Links (mod "profiles"): `system_profiles.pin` writes `pinned_sid`, `link_node_sids` (migration), `sid_mismatch` (launch gate in `verify_and_notify.system_profile_gate`).

### `ordering.py` — Card order: drag and drop or default (SYSTEM_PROFILE_SPEC.md 22)

- `SORT_DEFAULT_KEY = "sort_default"` (settings.json, shared by the GUI and the Пульт), `is_default(get_setting)`, `sort_key(dnd_pos, number, default, tie)`, `reorder(displayed, section_new)` -> `{key: position}`, `move(keys, src, dst)`.
- Positions: proxies `cfg["dnd_pos"]` (instances.json), profiles `dnd_pos` (system_profiles.json, `display_ordered` / `set_positions`, written by the mod). Drag and drop in the Overview: `overview_view.OverviewView.on_card_reorder` -> `VlessApp.on_card_reorder`; inside a mod section the host turns ⇅ off and sends the section's `reorder_action` with the keys in the new order.
- Running on top (12.11.2026, SYSTEM_PROFILE_SPEC.md 22.2): `RUNNING_FIRST_KEY = "running_first"` (default on, Overview filter menu), `is_running_first(get_setting)`, `running_first(items, is_running)` (stable: running first, the user order inside each part), `drop_order(section_new, base, is_running)` (a drop in that view saved back in the user order, `dnd_pos` never stores "on top").

### `auto_rotation.py` — Watcher mode Auto-Rotation (SYSTEM_PROFILE_SPEC.md 27)

- No Tk. Keeps up only the best N VLESS + M AmneziaWG of the current WorkSpace (`auto_rotation_vless_count` 15, `auto_rotation_awg_count` 5, 0..200; on/off `auto_rotation_enabled`) plus the always-watched proxies; state per WorkSpace in `runtime/auto_rotation.json`.
- Pure planner `compute_plan` (drop / promote / start / stop, hysteresis), `snapshot` (GUI thread) + `RotationEngine.plan` (worker) + `apply`, `prime` (start-up / switch-on fill), `outside_pool`, `is_member`, `counts` (Watcher pill); `Health` adapts `server_health`. Driven by `VlessApp._auto_rotation_tick` (30 s) and `proxy_watcher.is_watched` / `pills`.

### `server_health.py` — Server status history and ranking (SYSTEM_PROFILE_SPEC.md 28)

- No Tk. `server_key` (`scheme://host:port`), `HealthStore` (`runtime/server_health.json`, 50 samples per server, debounced atomic writes, `stats` / `score` 0..100 / `rank`), `probe_tcp`, `probe_target` (None for UDP: WireGuard, AmneziaWG, OpenVPN-UDP), `AsyncChecker`, `check_pool` (rate-limited TCP probe of idle proxies: 6 per call, a server at most every 300 s).
- Fed by the GUI status sweep (`VlessApp._start_status_sweep`, every `status_poll_interval_s`); read by `auto_rotation`.

### `vendor_c_active.py` - Registry of active Vendor C profiles (SYSTEM_PROFILE_SPEC.md 24) - to be implemented

- Spec only, the module does not exist yet. Writes `vendor_c_active.json` next to `system_profiles.json`: profiles with at least one installed set component (CLI, GUI, WSL-CLI), with email, port, components and Claude Code config folders.
- Refreshed on GUI start, set install / removal, repin, profile delete, end of tails cleanup, manual refresh and IPC `SP_ACTIVE`. Read by `mainSkill-claude` (`tools/freshest.py`) to pick the profiles that get skills.

### `tooltip.py` — Hover tooltip

- `Tooltip(widget, text_or_callable)`: shown after 450 ms below the pointer, hidden on leave / click; the text may depend on state (the ⇅ toggle in the Overview and the Пульт).

---

### `geo_ip.py` — Geo-IP & Country Detection

**Purpose**: Determine proxy exit country — offline from URL parsing and live through SOCKS5 tunnel.

**Size**: ~224 lines

**Two Detection Modes**:

1. **Offline** (`extract_country_hint(url)`) — parses VLESS URL:
   - Emoji flags in `#fragment` (e.g., `#🇫🇮 FINLAND 3 VLESS TCP`)
   - Country name words in fragment
   - Domain prefix matching (e.g., `fi.example.com` → Finland)

2. **Live** (`fetch_geo_via_socks(host, port)`) — connects through SOCKS5:
   - Primary API: `http://ip-api.com/json` → IP, country, city
   - Fallback API: `http://ipwho.is/`
   - 5-minute memory cache per `host:port`

**Functions**:

| Function | Description |
|----------|-------------|
| `extract_country_hint(url)` | Offline: parse country/flag/remark from VLESS URL |
| `fetch_geo_via_socks(host, port, timeout)` | Live: query geo API through SOCKS5 proxy |
| `fetch_geo_async(host, port, callback, fallback_url)` | Background thread wrapper with callback |
| `code_to_flag(code)` | Convert ISO 3166-1 alpha-2 → emoji flag |

**Domain Map**: Recognizes 21 country prefixes (fi, de, nl, us, uk, fr, se, ch, pl, at, it, es, tr, kz, ru, ua, sg, jp, etc.)

---

## Core Library (vless2socks/)

### `vless2socks/__init__.py`
Package marker with version string.

### `vless2socks/paths.py` — Application Directories

**Purpose**: Single source of truth for where the app's files live, identical for
`python gui.py` and for the frozen `.exe`.

**Size**: ~1,900 bytes

**Key Exports**:
- `APP_DIR` — writable working directory: next to the `.exe` when frozen, project
  root when run as a script. Holds `config.json`, `instances.json`,
  `settings.json`, `.env`, `bin/`, `runtime/`
- `BUNDLE_DIR` — read-only PyInstaller extraction dir (`sys._MEIPASS`); holds the
  bundled `*.example.json` templates
- `FROZEN` — whether we run from a PyInstaller build
- `bundled(name)` — path to a file baked into the build

**Why it exists**: PyInstaller's onefile mode unpacks the build into a temp
directory and points `__file__` there, so `Path(__file__).parent` does **not**
resolve next to the real `.exe`. Every module now imports `APP_DIR` from here
instead of computing its own root.

### `vless2socks/config.py` — Configuration Parser

**Purpose**: Parse CLI args and config.json into a unified `AppConfig` dataclass.

**Size**: ~5,500 bytes

**Key Exports**:
- `AppConfig` — dataclass holding all runtime configuration
- `load_config(path, **overrides)` — parse config file + CLI overrides
- `DEFAULT_CONFIG` — template dict for `--init-config`

### `vless2socks/url.py` — VLESS URL Parser

**Purpose**: Parse `vless://UUID@host:port?params#remark` URLs into structured config.

**Size**: ~12,500 bytes

**Handles**: `security` (tls/reality/none), `type` (tcp/ws/grpc), `flow` (xtls-rprx-vision), `sni`, `fp` (fingerprint), `pbk`/`sid` (reality), `path` (websocket), etc.

**Key Exports**:
- `parse_vless_url(url, strict=True)` — returns `ServerConfig`
- `ConfigError` — exception for invalid configs

### `vless2socks/backend.py` — Backend Engine Resolver

**Purpose**: Decide whether to use pure Python or Xray-core based on the VLESS profile.

**Size**: ~3,200 bytes

**Logic**:
- `auto` mode: use Python for basic TLS+TCP; use Xray for REALITY, XTLS, WebSocket, gRPC
- `python` mode: force pure Python (error if unsupported features)
- `xray` mode: force Xray-core (error if binary not found)

### `vless2socks/socks5.py` — Pure Python SOCKS5 Server

**Purpose**: Full SOCKS5 server implementation (RFC 1928) that tunnels through VLESS.

**Size**: ~19,400 bytes

**Supports**: CONNECT, BIND, UDP ASSOCIATE, username/password auth

### `vless2socks/socks_client.py` — SOCKS5 Client

**Purpose**: Client-side SOCKS5 connector for testing and geo-IP lookups.

**Size**: ~6,800 bytes

**Key Functions**:
- `http_get_via_socks5(host, port, ...)` — make HTTP GET through SOCKS5 proxy

### `vless2socks/protocol.py` — VLESS Protocol

**Purpose**: VLESS handshake and framing (command, UUID auth, address encoding).

**Size**: ~7,300 bytes

### `vless2socks/vless.py` — VLESS Connection Handler

**Purpose**: High-level VLESS connection: TLS handshake + VLESS protocol + data relay.

**Size**: ~6,700 bytes

### `vless2socks/transport.py` — Transport Layer

**Purpose**: TLS/TCP connection establishment with SNI, ALPN, and fingerprint support.

**Size**: ~3,600 bytes

### `vless2socks/relay.py` — Bidirectional Relay

**Purpose**: Bidirectional data copying between client and VLESS tunnel (asyncio streams).

**Size**: ~4,800 bytes

### `vless2socks/doctor.py` — Step-by-Step Diagnostics

**Purpose**: Comprehensive troubleshooting: parameters → DNS → TCP → TLS → VLESS handshake → HTTP → UDP.

**Size**: ~32,800 bytes

**Output**: Colorized step-by-step report with ✅/❌ per check.

### `vless2socks/selftest.py` — Tunnel Test

**Purpose**: Quick connectivity check through the tunnel.

**Size**: ~3,900 bytes

**Functions**:
- `check_tunnel(config, host, port, path)` — direct VLESS test
- `check_through_socks5(config, host, port, path)` — test via running SOCKS5 proxy

### `vless2socks/ipcheck.py` — IP Comparison

**Purpose**: Compare direct external IP vs. tunnel exit IP to verify tunneling works.

**Size**: ~10,100 bytes

### `vless2socks/logging_setup.py` — Logging Configuration

**Purpose**: Configure console output encoding (handle Windows cp866/cp1251 vs UTF-8).

**Size**: ~3,400 bytes

---

## Xray Integration (vless2socks/xray/)

### `xray/__init__.py`
Package exports: `XrayProcess`, `XrayStartupError`, `build_xray_config`, `XRAY`.

### `xray/binary.py` — Binary Discovery

**Purpose**: Locate xray-core executable in `bin/`, project root, or system PATH.

**Size**: ~2,900 bytes

### `xray/config_builder.py` — Config Generator

**Purpose**: Generate Xray JSON config from `AppConfig` with inbound SOCKS5 and outbound VLESS.

**Size**: ~11,400 bytes

**Supports**: Legacy vnext format (xray < v26) and modern format, REALITY settings, WebSocket, gRPC.

**Key Function**: `redact_config(cfg)` — remove UUIDs and passwords for display.

### `xray/runner.py` — Process Manager

**Purpose**: Start/stop/supervise Xray-core subprocess with automatic restart on crash.

**Size**: ~13,300 bytes

**Class `XrayProcess`**:
- `start()` — launch xray subprocess with generated config
- `stop()` — graceful terminate → force kill
- `supervise()` — coroutine that restarts xray on unexpected exit

---

## Tools

### `tools/get_xray.py` — Xray-Core Downloader

**Purpose**: Auto-download latest Xray-core release from GitHub to `bin/`.

**Size**: ~10,700 bytes

**Usage**: `python -m tools.get_xray`

### `tools/selftest_all.py` — Comprehensive Self-Test

**Purpose**: Run full test suite (config parsing, tunnel test, IP check, doctor) with formatted report.

**Size**: ~8,700 bytes

---

## Configuration Files

> **Rule: every setting travels with backups (since 02.11.2026).** Every user-facing option, flag or
> selection of the app - Options, Overview view state, Watcher selection, groups, WorkSpaces,
> proxy flags (System_Proxy, TelegramProxy, WorkProxy, Bridge, On-Bridge, killswitch, ...) - must be
> stored in a file that `backup_manager` puts into the `.hbak` backup and restores from it:
> app-wide settings in `settings.json` (with a default in `settings_manager.DEFAULT_SETTINGS`),
> per-proxy settings in that proxy's object in `instances.json`. Data with its own file is added to
> `create_backup_archive()` / `restore_encrypted_backup()` explicitly (example: `ip_history.json`).
> A new setting that lives anywhere else (registry, a side file, memory only) is a bug. Runtime state
> (process ids, `instances/.instance_<id>.json`, caches, `runtime/`) is not a setting and is not backed up.
>
> | Setting | Where | In backup |
> |---|---|---|
> | Options, language, ports, backups, Watcher (`watcher_enabled`, `watcher_targets`) | `settings.json` | yes |
> | Groups (`proxy_groups`), group tabs, Overview view (`overview_view_mode`) | `settings.json` | yes |
> | WorkSpaces (`workspaces`), "SystemProfile - pin on top" (`sp_pin_top`) | `settings.json` | yes |
> | Per-proxy flags and memberships (`system_proxy`, `telegram_proxy`, `work_proxy`, `bridge`, `on_bridge`, `killswitch`, `groups`, `workspaces`, `order`, `name`) | `instances.json` | yes |
> | Watcher Auto-Rotation (`auto_rotation_enabled`, `auto_rotation_vless_count`, `auto_rotation_awg_count`), status sweep period (`status_poll_interval_s`), Overview "Running on top" (`running_first`) | `settings.json` | yes |
| Proxy IP history (60 days) | `ip_history.json` | yes |
| Auto-Rotation set (`runtime/auto_rotation.json`), server status history (`runtime/server_health.json`) | `runtime/` | no (runtime state) |
> | Master password | `.env` | yes |
> | GUI profiles (SystemProfile): numbers, pins, names, e-mails | `system_profiles.json` | yes, as a `backup_files` entry of mod "profiles" (the backup is encrypted; only while the mod is installed) |


### `config.json` — Single Proxy Config

```json
{
  "url": "vless://UUID@host:443?security=tls&type=tcp&sni=host#remark",
  "listen": "127.0.0.1:1080",
  "username": "",
  "password": "",
  "udp": true,
  "connectTimeout": 10,
  "udpIdleTimeout": 60,
  "logLevel": "info",
  "backend": "auto",
  "xrayPath": "",
  "xrayLegacyConfig": false
}
```

Used by CLI (`main.py -c config.json`) and standalone tray widget.

### `instances.json` — Multi-Proxy Config

Array of proxy config objects (same structure as config.json). Used by GUI to manage unlimited proxies.

```json
[
  { "url": "vless://...", "listen": "127.0.0.1:1080", ... },
  { "url": "vless://...", "listen": "127.0.0.1:1081", ... }
]
```

### `settings.json` — Application Preferences

```json
{
  "language": "en",
  "force_port_takeover": true,
  "autostart_proxies": true,
  "start_minimized_tray": false,
  "auto_reconnect": true,
  "reconnect_intervals": "10, 15, 30, 60, 120, 180, 30",
  "auto_backup_enabled": false,
  "backup_interval_hours": 24,
  "backup_dir": "C:\\Users\\...\\Documents\\VlessBackups",
  "last_backup_time": "-",
  "backup_password": ""
}
```

### `.env` — Password Storage

```env
BACKUP_PASSWORD="your_master_password_here"
```

### `config.example.json` — Template

Clean template with placeholder UUID for new users to fill in.

---

## Batch Launchers

| Script | Command | Description |
|--------|---------|-------------|
| `install.bat` | `.venv` + deps + Xray-core + config templates | First-time setup, idempotent |
| `start.bat` | `pythonw gui.py` (runs `install.bat` first if needed) | Recommended way to launch |
| `build.bat` | `.venv` + PyInstaller if missing, then `pyinstaller vless2socks.spec` | Build both .exe into `dist/` |
| `gui.bat` | `pythonw gui.py` | Launch GUI (auto-installs pystray/Pillow if missing) |
| `run.bat` | `python main.py -c config.json` | Start CLI proxy (creates config template if missing) |
| `tray.bat` | `pythonw tray_widget.py` | Launch standalone tray widget |
| `check.bat` | `python main.py -c config.json --test` | Test tunnel connectivity |
| `checkip.bat` | `python main.py -c config.json --ip` | Direct vs. tunnel IP comparison |
| `doctor.bat` | `python main.py -c config.json --doctor` | Run full diagnostics |
| `get_xray.bat` | `python -m tools.get_xray` | Download Xray-core binary |
| `selftest.bat` | `python -m tools.selftest_all` | Run comprehensive self-test |
| `test.bat` | `python -m unittest discover tests` | Run unit tests (устарело: Tk-набор не запускается, решение пользователя 15.11.2026; тесты - только `webui_proto/e2e/run_shards.mjs`, см. TESTING.md) |

---

## Data Flow Diagrams

### Proxy Start Flow (GUI)

```
User clicks "▶ ON"
      │
      ▼
ProxyInstance.start()
      │
      ├── Write instances/.instance_N.json (per-instance config)
      │
      ├── Force port takeover? ─yes─► kill_processes_on_port()
      │                               │
      │                               ▼
      │                          netstat -ano → taskkill /F /PID
      │
      ├── subprocess.Popen(proxy_command(...))
      │      script build : python main.py        -c instances/.instance_N.json
      │      frozen  build: vless2socks.exe --cli -c instances/.instance_N.json
      │
      ├── Thread: _reader() → read stdout → append to log_lines deque
      │
      └── Thread: _watcher() → wait for process exit
              │
              ├── Normal exit → update UI (stopped)
              │
              └── Unexpected exit → _schedule_reconnect()
                      │
                      ▼
                  after(delay_ms) → _do_reconnect() → start()
```

### Backup Flow

```
User clicks "Create Backup"
      │
      ▼
export_encrypted_backup(password)
      │
      ├── create_backup_archive()
      │   └── ZIP(instances.json, config.json, settings.json, .env, ip_history.json,
      │           + mod_host.backup_files(): system_profiles.json, logs/profile_tails.log of mod "profiles")
      │
      ├── os.urandom(16) → salt
      ├── os.urandom(12) → nonce
      ├── derive_key(password, salt) → PBKDF2 → 256-bit key
      │
      ├── AESGCM(key).encrypt(nonce, zip_bytes, MAGIC_HEADER)
      │
      └── Write: HBAK\x01 | salt | nonce | ciphertext
              → vless2socks_backup_YYYYMMDD_HHMMSS.hbak
```

### Geo-IP Detection Flow

```
Proxy becomes healthy (port responds)
      │
      ▼
check_geo_now() → fetch_geo_async(host, port, callback)
      │
      └── Background Thread:
              │
              ├── HTTP GET http://ip-api.com/json via SOCKS5
              │   └── Returns: { country, countryCode, query(IP), city }
              │
              ├── On failure: HTTP GET http://ipwho.is/ via SOCKS5
              │
              └── callback(result) → update geo_card_label in UI
```

---

## Моды (mods)

> Контракт: `MODS_CONTRACT.md` (v1, этапы 1-2, дополнения "Stage 3 — MOD_CARDS" и "Stage 4" (v2); план этапа 4 - `MODS_STAGE4_PLAN.md`). Мод - **отдельный процесс со своим окном**; хост (`gui.py`) знает мод только по манифесту и IPC и никогда не импортирует код мода.

### Раскладка `mods/<id>/`

```
<APP_DIR>/mods/<id>/manifest.json   # описание мода
<APP_DIR>/mods/<id>/main.py         # точка входа: скрипт (dev) или runpy внутри exe (frozen)
<APP_DIR>/mods/<id>/...             # собственный код мода
```

`APP_DIR` - папка `gui.py` (dev) / `vless2socks.exe` (frozen), `vless2socks.paths.APP_DIR`.

### `manifest.json`

| Поле | Обяз. | Смысл |
|------|-------|-------|
| `id` | да | `[a-z0-9_-]+`, совпадает с именем папки |
| `api` | | версия API хоста, под которую написан мод; больше `MOD_API_VERSION` -> мод пропускается |
| `version` | | версия мода (`"1.0.0"`) |
| `name` | да | `{"ru": ..., "en": ...}` |
| `description` | | `{"ru": ..., "en": ...}` |
| `icon` | | эмодзи для вкладки (`"🧩"`) |
| `entry` | да | файл входа относительно папки мода (`"main.py"`) |
| `control_port` | | свой TCP-порт единственного экземпляра (протокол ниже) |
| `autostart_setting` | | ключ bool в `settings.json`: хост открывает мод при старте (галочка на странице мода) |
| `service` | | (api 2) `true` - хост запускает мод с `--background` при старте (через 1.5 с после IPC-сервера), если он включён и не запущен |
| `backup_files` | | (api 2) файлы мода относительно `APP_DIR` (`/`, без `..`, без диска) - входят в бэкапы хоста; неверная запись - манифест битый |
| `ipc_commands` | | (api 2) имена команд IPC хоста `[A-Z][A-Z0-9_]*`, которые хост пересылает моду (`IPC <строка>`); имена самого хоста пропускаются с предупреждением, при совпадении выигрывает первый мод по id |

Битый манифест (не JSON, нет `id` / `entry` / `name`, `id` != папка, `api` новее хоста) - мод пропускается, в лог предупреждение, хост не падает.

### `mod_host.py` — хост модов (без tkinter)

- Константы: `MOD_API_VERSION = 2` (манифесты api 1 загружаются), `BACKGROUND_FLAG = "--background"`, `RUNTIME_ROOT` (`APP_DIR/runtime/mods`; тесты переносят во временную папку), `MODS_DIR_NAME = "mods"`, `DISABLED_KEY = "mods_disabled"` (список выключенных id в `settings.json`).
- `ModManifest` (frozen dataclass): поля манифеста + `dir`; `title(lang)` - `name[lang]`, иначе `en`, иначе `ru`, иначе `id`; `entry_path()` = `dir / entry`.
- `load_manifest(mod_dir)` - манифест или `ModError(ValueError)` с причиной. `discover(mods_dir=None, log=None)` - все исправные моды, по `id`; на каждый битый - `log(msg)`.
- `is_enabled(m, settings_get)` - `id` нет в `mods_disabled`.
- `launch_command(m, frozen, executable, extra=())`: frozen - `[vless2socks.exe, "--mod", id, *extra]`; dev - `[<APP_DIR>\.venv\Scripts\pythonw.exe (или pythonw.exe рядом с текущим python), main.py мода, *extra]`.
- `code_stamp(m)` - `str(int(mtime))` самого нового `*.py` в папке мода (`"0"` при ошибке).
- `send_control(m, cmd, timeout=1.0)` - одна строка на `127.0.0.1:control_port`, ответ или `None`.
- `request_control(m, line, timeout=30.0)` - то же, но читает **весь** однострочный ответ (до 4 МБ; ретрансляция `IPC <строка>`).
- `ensure_running(m, popen, wait, timeout=8.0) -> bool` - `PING`, иначе запуск с `--background` и `PING` каждые 0.3 с до `timeout`.
- `backup_files(mods=None)` - объединение `backup_files` установленных модов (проверенное, по алфавиту); `relay_table(mods=None)` - `{команда: манифест}`; `runtime_dir(mod_id)` = `RUNTIME_ROOT/<id>` (кэши хоста).
- Вызовы, ждущие мод (`send_control` / `request_control` / `ensure_running`), - только в фоновых потоках: поток Tk никогда не ждёт мод.
- `open_mod(m, popen, wait)`: мод отвечает на `PING` -> если `VERSION` равен `code_stamp` - `SHOW`, `"shown"`; иначе `QUIT` (не `OK` - `SHOW`, `"shown (old version)"`), ждёт до 3 с, пока `PING` замолчит, запускает заново - `"restarted (newer code)"`. Не отвечает / нет порта - `popen(launch_command(m), cwd=APP_DIR)` - `"started"`.
- `run_mod_in_process(mod_id, mods_dir=None, rest=None)` - ветка exe `--mod <id> [args]`: папка мода в `sys.path`, `sys.argv = [entry, *rest]`, `runpy.run_path(entry, run_name="__main__")`. Старый `--profiles-console` = `--mod profiles`.
- Тесты: `tests/test_mod_host.py` (всё во временных папках, реальные `mods/` и `settings.json` не трогаются, сокеты только на свободных эфемерных портах).

### Протокол управления мода (свой порт, строка в ответ на строку)

`PING` -> `OK` · `SHOW` -> `OK` (поднять окно) · `VERSION` -> штамп кода (правило `code_stamp`) · `QUIT` -> `OK` (затем выход).
Этап 4: `IPC <исходная строка>` -> тот же JSON, что раньше отвечал хост (неизвестное - `UNKNOWN`); `EVENT <имя> <json>` -> `OK` (`backup_restored`, `services_restarted`, неизвестные имена пропускаются). Одно соединение - один поток в моде: долгая работа не блокирует `PING`.

### IPC хоста (`vless2socks/ipc_server.py`, порт 10199, JSON-ответ)

- `MOD_HELLO <id> <api>` -> `{"ok": true, "host_api": 1, "app_version": "<ver>"}`; `api` новее хоста -> `{"ok": false, "error": "api too new"}`.
- `MOD_LIST` -> `{"ok": true, "mods": [{"id", "version", "api", "enabled"}]}`.
- Этап 4: `SP_*` / `GET_SYSTEM_PROFILES` хост больше не обрабатывает - это `ipc_commands` мода "profiles": `ipc_server` отдаёт команды вне `COMMANDS_WITH_ARGS` в `on_other(name, raw_line)`, хост пересылает строку моду (`request_control(m, "IPC " + line, 30)`); мод не отвечает - сразу `UNKNOWN` (скрипты пишут файл сами).
- API узлов для модов: `NODE_LIST`, `NODE_CHECK_IP <port> [bridge]`, `NODE_SET_ON_BRIDGE <sid> <0|1>`, `NODE_SHOW <port>`, `NODE_BRIDGE_SETUP <port>`, `NODE_START|NODE_STOP|NODE_RESTART <port>`, `SERVICES_RESTART <wsl|work|system|telegram>`, `MOD_NODE_TAGS <mod_id> <json>` (выполняются в потоке GUI через `after(0)` + ожидание 15 с, иначе `gui busy`).

### Вкладка "🎛 Моды" (GUI хоста)

- Клик по вкладке "🎛 Моды" выдвигает (slide down) **второй ряд вкладок**: по вкладке на каждый найденный **включённый** мод, текст `"{icon} {title(lang)}"`. Страница мода: иконка, название, описание, версия, кнопка "Открыть" / "Open". Клик по вкладке мода (не перетаскивание) -> `mod_host.open_mod`.
- Нет модов - в ряду страница-заглушка "Моды не установлены" (i18n).
- Порядок вкладок меняется перетаскиванием (drag and drop) и сохраняется в `settings.json`: основной ряд - `nav_tab_order`, ряд модов - `mods_tab_order` (id вида `mod:<id>`).
- `self.profiles_frame` - рамка мода "profiles", если он установлен (совместимость), иначе код к `None` устойчив. `gui.py` больше не импортирует `profiles_console` (и, с этапа 4, ни одного модуля мода).
- Этап 4: на странице каждого мода с `autostart_setting` - своя галочка автозапуска; в трее подменю "🎛 Моды" - пункт на каждый включённый мод (`open_profiles_console` - однострочный псевдоним).

### Мод "profiles" (этап 2)

`mods/profiles/` = манифест (`control_port` 10198, `autostart_setting` `profiles_console_autostart`) + `main.py` + `profiles_console.py` (перенесён `git mv`). Пульт пользуется библиотеками хоста (`settings_manager`, `i18n`, ...) через `APP_DIR` в `sys.path`; его `HERE` (`.venv`, `v2s.ico`, `gui.py`) указывает на `APP_DIR`, а не на папку мода. Состав мода после этапа 4 - ниже, "Этап 4".

### Этап 3: карточки от мода (MOD_CARDS)

> Контракт: `MODS_CONTRACT.md`, раздел "Stage 3 — MOD_CARDS" (дополнение к v1).

**Кто чем владеет.** Мод владеет **профильной частью** карточки: шапка секции (иконка, имя, счётчик, кнопка "+ Профиль", подсказка), порядок карточек, номер `{L}`, имя, бейджи, кнопки, галочка выбора, контекстное меню. Хост владеет **частью узла** и заполняет её **вживую** при каждой перерисовке по `node_port` карточки: индикатор состояния, строка `SystemProxy: <узел> :<порт> ...`, гео, глобус, Bridge. Поэтому смена состояния узла видна сразу (как раньше), а мод пушит только при изменении данных профилей. Часть узла считает тот же код, что и у встроенных карточек (общий помощник, вынесенный из `_sp_card_model`), - оба пути рисуют её одинаково.

**Push и heartbeat.** Мод шлёт на IPC хоста (порт 10199) одну строку `MOD_CARDS <mod_id> <json>` -> `{"ok": true}` / `{"ok": false, "error": "..."}`:
- при каждом изменении своих данных и **не реже раза в 15 с** (heartbeat, тот же JSON допустим);
- хост считает карточки мода **живыми**, пока последний push моложе **45 с** (`LIVE_SECONDS`);
- иначе (мод не запущен, завис, прислал битый JSON) хост рисует **кэш** последнего push (`runtime/mods/<id>/cards.json`) с подсказкой "данные на HH:MM" и кнопкой "▶ Запустить" (этап 4; встроенные карточки `_sp_rows` удалены).

**Хост -> мод** (порт управления мода, строка на строку):
- `REFRESH` -> `OK`: по ⟳ хоста и внешнему IPC `REFRESH` - мод перечитывает свои данные и `NODE_LIST` и присылает `MOD_CARDS` быстро (< 1 с).
- `ACTION <json>` -> `OK`: нажато действие вида `"mod"`: `{"card": key, "id": action_id, "args": [...]}`.

**JSON (UTF-8, одна строка, <= 256 КБ, `MAX_BYTES`)** - кратко:

| Объект | Поля |
|--------|------|
| корень | `api` (<= `MOD_API_VERSION`), `mod` (= id мода из команды), `rev`, `lang`, `section` |
| `section` | `key` (у "profiles" - `proxy_groups.PROFILE_CATEGORY_ID`), `icon`, `name`, `count_text`, `button` (BUTTON или `null`), `hint` (текст или `null`), `cards` (список CARD в порядке показа) |
| CARD | `key` (уникален в секции; у "profiles" - id профиля строкой), `order_text`, `order_action`, `name`, `rename_action`, `node_port` (int или `null`), `node_label` (`"SystemProxy"`), `no_node_text`, `badges` (список BADGE), `buttons` (список BUTTON), `select` (id для режима выбора или `null`), `context_action` |
| BADGE | `text`, `color`, `action` (клик) или `null`, `edit` (`{"value", "action"}` - двойной клик, введённый текст добавляется в `args`) или `null` |
| BUTTON | `text`, `short` (короткий текст или `null`), `name`, `enabled`, `style` (`control` / `accent`), `action` |
| ACTION | `{"kind": "host", "cmd": <из белого списка>, "args": [...]}` или `{"kind": "mod", "id": <своё id действия>, "args": [...]}` |

Цвета - семантические имена `peach | muted | text | green | yellow | red | blue`; хост переводит их в свою палитру, неизвестное -> `text`.

**Белый список команд хоста** (`kind: "host"`, `HOST_COMMANDS`) - таблица ниже - состояние этапа 3. **С этапа 4** в нём только `node.copy_ip` [port], `node.bridge_setup` [port], `node.show` [port] (`_jump_to_instance`) и `view.section` [key] (`set_overview_view_mode(proxy_groups.group_view_mode(key))`); любые `sp.*` отклоняются со строкой в лог, а прежние `sp.*` стали действиями мода (`create`, `logical`, `rename`, `set_email`, `set_manual_ip`, `open_component`, `service_names`, `chrome`, `repin`, `context_menu`; соответствие - MODS_CONTRACT.md "Stage 4"):

| cmd | args | метод хоста |
|-----|------|-------------|
| `sp.create` | `[]` | `_sp_create` |
| `sp.logical` | `[pid]` | `_sp_prompt_logical` |
| `sp.rename` | `[pid]` | `_sp_prompt_rename` |
| `sp.set_email` | `[pid, text]` (blur - хост) | `_sp_set_email` |
| `sp.set_manual_ip` | `[pid, text]` | `_sp_set_manual_ip` |
| `sp.open_component` | `[pid, "cli"/"gui"/"wslcli"]` | `_sp_open_component` |
| `sp.service_names` | `[pid]` | `show_service_names(None, pid)` |
| `sp.chrome` | `[pid]` | `open_chrome_for_profile` |
| `sp.repin` | `[pid]` | `_open_repin_modal` |
| `sp.context_menu` | `[pid]` (+ позиция указателя - хост) | `_open_sp_context_menu` |
| `node.copy_ip` | `[port]` | `copy_proxy_ip(node)` |
| `node.bridge_setup` | `[port]` | `open_bridge_setup(node)` |

Неизвестная команда / неверные аргументы - пропуск со строкой в лог, исключение в Tk не уходит. Галочка выбора (`select`): этап 3 - `_selected_sp`; этап 4 - общий `_selected_mod[mod_id]` (ключи карточек хоста всегда `("mod", mod_id, key)`).

**`mod_cards.py` (хост, без tkinter, чистый модуль):**
- `MAX_BYTES = 256 * 1024`, `LIVE_SECONDS = 45`, `CardsError(ValueError)`.
- `parse(raw, mod_id) -> dict` - проверка схемы и нормализованный dict; иначе `CardsError`.
- `CardsStore(clock=..., cache_root=...)` - потокобезопасное хранилище (этап 4: кэш `runtime/mods/<id>/cards.json`, `load_cached(mod_ids)`, `cached(mod_id) -> (data, saved_at) | None`): `put(mod_id, data) -> bool` (`True`, если изменились `rev` или JSON, а также первый push после того, как карточки устарели - хост перерисует), `forget(mod_id)`, `live(mod_id) -> dict | None` (`None`, если push не было или он старше `LIVE_SECONDS`).
- `HOST_COMMANDS: dict[str, tuple[int, ...]]` - команда -> допустимые числа аргументов (до текста, который добавляет хост).
- `check_action(action) -> ("host"|"mod", cmd_или_id, args)`; иначе `CardsError`.
- `color(name, palette) -> hex`, неизвестное -> `palette["text"]`.
- `gui.py` превращает живую секцию в `HeaderModel` / `CardModel` (`overview_view.py`) и привязывает действия.
- Тесты: `tests/test_mod_cards.py`.

**`mods/profiles/cards.py` (мод, чистый модуль без tkinter и без импорта `gui` / `mod_cards`):** (описание этапа 3; с этапа 4 действия - действия мода, добавлены `topology`, `reorder_action`, `bulk_actions`, `validate: "ip"`, данные - из хранилища мода + `NODE_LIST`) `build_cards(data, lang, rev, ...)` превращает ответ `GET_SYSTEM_PROFILES` в JSON контракта для секции "🧩 Профили (SystemProfile)": карточка на профиль с тем же содержимым, что у `_sp_rows` / `_sp_card_model` (только профильная часть), действия - команды `sp.*` / `node.*` из белого списка (`host(cmd, *args)`); `card_of(p, lang)` - одна карточка. Пока пользуется модулями хоста (`system_profiles`, `service_names`, `ordering`, `settings_manager`, `proxy_groups`, `i18n`; этап 4 их перенесёт). Отправляет Пульт (`profiles_console.py`): `MOD_CARDS` при изменении данных, по `REFRESH` и heartbeat раз в 15 с.

### Этап 4: SystemProfile целиком в моде "profiles"

> Контракт: `MODS_CONTRACT.md`, раздел "Stage 4" (= §5.0 `MODS_STAGE4_PLAN.md`, замороженные интерфейсы).

**Хост ничего не знает о профилях.** `gui.py`, `backup_manager.py`, `chrome_launch.py`, `service_names.py` и прочие
модули хоста не импортируют `system_profiles`, `profile_tails`, `profile_delete`, `vendor_c_accounts`,
`claude_accounts`, `wsl_gui_update` и ничего из `mods/` (проверяет `tests/test_host_decoupling.py`, AST). В `VlessApp`
нет `_sp_*`, `system_profiles_data`, `_sp_rows`, команд `sp.*`. Хост владеет узлами / портами и говорит с модами только
общими API: метки узлов, API узлов, ретрансляция IPC, файлы бэкапа, события, действия карточек.

**Перенесено `git mv` в `mods/profiles/`:** `system_profiles.py` (+ `profile_sid`, `PROFILE_PREFIX`, `port_of_profile`),
`profile_tails.py`, `profile_delete.py`, `vendor_c_accounts.py` (сам ставит `APP_DIR` в `sys.path`), `claude_accounts.py`,
`wsl_gui_update.py`. Новые модули мода: `store.py` (load -> change -> atomic save, `handle_ipc(line)` с прежними ответами
`_ipc_sp_apply`), `host_api.py` (клиенты `NODE_*`, `SERVICES_RESTART`, `MOD_CARDS`, `MOD_NODE_TAGS`), `node_tags.py`
(хранилище + узлы -> `MOD_NODE_TAGS`), `dialogs.py` (окна перепривязки, выбора узла, контекстные меню, хвосты),
`texts.py` (строки только мода ru/en, остальные - из `i18n` хоста). `system_profiles.json` и `logs/profile_tails.log`
остаются в `APP_DIR` (формат прежний, миграции нет).

**Метки узлов (`MOD_NODE_TAGS`, хост `mod_nodes.py`, без tkinter).** Мод шлёт полный набор (`"complete": true`) меток
по портам: `label` (строка узла на вкладке прокси и в карточке), `badges`, `links` (строки меню "…"), `protected`
(причина защиты: узел нельзя удалить / сменить URL без подтверждения - `_node_lock_reason`), `keep_fresh` (свежий IP и
ротация мостов - `_tagged_upkeep` / `_rotate_bridges`, только пока мод живой), `menu` (пункты меню карточки прокси), и
`default` для узлов с флагом (`when: "system_proxy"`). Метки **не устаревают**: порт пропал из нового полного набора -
метки сняты (= открепление). Кэш: `APP_DIR/runtime/mods/<id>/node_tags.json` (`{"saved_at", "data"}`), читается при
старте для каждого установленного мода, поэтому закреплённые узлы защищены и без запущенного мода.
`NodeTagsStore(cache_root, clock)`: `load_cached`, `put`, `for_port`, `lock_reason`, `live`, `keep_fresh_ports`.

**Бэкап.** `backup_manager.create_backup_archive(extra_files=None)` берёт `mod_host.backup_files()` и пишет их список в
манифест архива (`mod_files`); восстановление - `mod_files ∪ backup_files()` с проверкой zip-slip; после него хост шлёт
модам `EVENT backup_restored {}`. Старые архивы с `system_profiles.json` восстанавливают его, пока мод установлен.

**Перезапуск служб.** Мод просит хост `SERVICES_RESTART wsl` (HUD и блокировка хоста; хоста нет - мод перезапускает WSL
сам); после `execute_restart_services` хост шлёт `EVENT services_restarted {"which": [...]}`.

**Внешние скрипты.** `new_claude/*.py`, `tools/ui_shot.py`, `tools/overview_shot.py` ставят `APP_DIR/mods/profiles` в
`sys.path`; `vendor_c_sync.py` (запускается из `.bat` как `python C:\MyFiles\vless2socks\vendor_c_sync.py --port N`) -
`<своя папка>/mods/profiles`. IPC `GET_SYSTEM_PROFILES` / `SP_*` от скриптов хост пересылает моду; мод не запущен -
`UNKNOWN`, скрипты работают с файлом. Сборка: `vless2socks.spec` - модули мода в `MOD_IMPORTS`, `mod_cards` /
`mod_nodes` в hiddenimports хоста.

**Тесты.** `tests/__init__.py` переносит `mod_host.RUNTIME_ROOT` во временную папку и подменяет у `gui.mod_host`
`open_mod` / `ensure_running` (не запускают процессов) и `send_control` / `request_control` (никогда не ходят на
реальные порты 10198 / 10199). `tests/helpers.py` - `tag_node(app, port, protected=..., keep_fresh=True)`: метки
узла, как от мода, без процесса мода; `push_tags` / `push_cards` - настоящие метки и карточки мода из данных профилей;
`console_patches` - окно Пульта в тесте без сервера, трея и пушеров. `tests/gui_base.py` - общая база GUI-тестов (`_Base`,
`dialogs()` - окна мода с поддельным хостом). `test_mod_nodes`, `test_mod_relay`, `test_node_tags_gui`, `test_backup_mod_files`,
`test_profiles_store`, `test_profiles_dialogs`, `test_profiles_order`, `test_profiles_repin_window`, `test_mod_section_view`,
`test_external_scripts` (скрипты из чужой папки, хост или мод не отвечают), `test_ipc_commands`, `test_host_decoupling`.

### План

- **Этап 3 - `MOD_CARDS`** - сделан (06.11.2026), см. выше.
- **Этап 4** - сделан (06.11.2026), см. выше: `system_profiles` и команды `SP_*` в моде "profiles"; хост даёт моду общие хуки - метки узлов, API узлов, ретрансляция IPC, бэкап, события; встроенные карточки `_sp_rows` удалены.

---

## OpenVPN Support

OpenVPN profiles are served as ordinary SOCKS5 ports, like VLESS and WireGuard.

| Module | Role |
|--------|------|
| `vless2socks/openvpn.py` | `build_profile()` folds a .ovpn plus picked files (CA, cert, key, PKCS#12, tls-auth/tls-crypt/-v2) into one self-contained `client.ovpn` (+ `auth.txt`, `askpass.txt`); `OpenVPNTunnel` starts `openvpn.exe` through the OpenVPN Interactive Service (no admin; direct spawn when elevated), drives it over the management interface in client mode (openvpn quits if `main.py` dies) and reports the tunnel adapter, local IP and pushed DNS |
| `vless2socks/url.py` → `OpenVPNServer` | `openvpn://host:port/?proto=udp&profile=<client.ovpn>[&via=host:port]#remark`; `via` = local SOCKS5 openvpn reaches the server through (when the ISP blocks OpenVPN) |
| `vless2socks/xray/config_builder.py` → `_openvpn_outbound()` | `freedom` outbound bound to the tunnel adapter (`sockopt.interface`), DNS from the server, no `sendThrough` |
| `main.py` → `openvpn_tunnel()` | brings the tunnel up before xray and down after; the proxy exits with code 2 when the tunnel drops so the GUI reconnects |
| `openvpn_dialog.py` | profile editor on the proxy tab ("⚙ Configure OpenVPN"): load/paste .ovpn, certificate/key files, login/password, key password, SOCKS5 upstream, OpenVPN install via winget |
| `entry_clipboard.py` | Ctrl+V/C/X/A (EN/RU layouts) and right-click Paste/Copy/Cut menu for `tk.Entry`, shared by `gui.py` and the inline badge editors in `overview_view.py` |

System routing is untouched: `--route-nopull` plus `--pull-filter ignore` for `redirect-gateway`, `block-outside-dns`, `dhcp-option`, routes; the only route added is `0.0.0.0/0` with metric 9999 on the tunnel adapter, which the bound xray socket uses. Profiles live in `instances/openvpn/<id>/`. Tests: `tests/test_openvpn_support.py`.
