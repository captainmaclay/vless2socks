# MODS_STAGE4_PLAN.md — moving SystemProfile out of the host into mod "profiles"

Branch `feature/mods`, on top of MODS_CONTRACT.md stages 1-3. Line numbers: gui.py at commit fc7e3ab (13 345 lines).
Backup before stage 4: tag `backup/pre-stage4-20261106_0024`, C:\proj\vless2socks_backups\pre_stage4_20261106_0024\.

Goal: gui.py, backup_manager.py and every other host module import none of `system_profiles`, `profile_tails`,
`profile_delete`, `vendor_c_accounts`, `claude_accounts`, `wsl_gui_update`. No `_sp_*` methods, no
`system_profiles_data`, no legacy `_sp_rows` fallback, no `sp.*` card commands in the host. The host owns proxies /
nodes / ports and talks to mods only through generic APIs: node tags, node API, IPC relay, backup files, events,
card actions.

## 1. Inventory (host side today)

### 1.1 Imports
- gui.py:44-49, 54-55 `system_profiles, profile_tails, chrome_launch, ordering, service_names, wsl_gui_update, profile_delete`
- gui.py:75-93 `from vendor_c_accounts import get_vendor_c_account_for_port, get_default_account_num` (fallback claude_accounts, stubs)
- chrome_launch.py:34 `import system_profiles` (only `port_of_profile` :117-123)
- backup_manager.py:40-46 `SYSTEM_PROFILES_FILE, TAILS_LOG_FILE, TAILS_LOG_ARC` (paths)
- vless2socks/ipc_server.py:13-30 COMMANDS_WITH_ARGS has GET_SYSTEM_PROFILES, SP_* and NODE_SET_ON_BRIDGE
- vless2socks.spec:85-86 hiddenimports vendor_c_accounts, claude_accounts; MOD_IMPORTS only profiles_console

Host libraries that STAY (profile parts removed): `ordering.py` (generic); `service_names.py` keeps
ensure_proxy_sids / proxy_sid / shown_name, `profile_sid` + `PROFILE_PREFIX` move to the mod; `chrome_launch.py`
keeps Chrome per port, `port_of_profile` + its `import system_profiles` move to the mod.

### 1.2 Other importers of the moving modules
- mod: mods/profiles/profiles_console.py:43-49, mods/profiles/cards.py:17-21
- moving together: profile_tails.py:33, profile_delete.py:16-17, wsl_gui_update.py:30, vendor_c_accounts.py:23-27
  (puts dirname(__file__) on sys.path :23-25 — must use APP_DIR after the move); claude_accounts.py = `from vendor_c_accounts import *`;
  vendor_c_sync.py and claude_account_sync.py are script shims.
- in-repo scripts: new_claude/add_vendor_c_cli_instance.py:24-25, add_vendor_c_gui_instance.py:28-29,
  add_vendor_c_wslcli_instance.py:28-30, migrate_system_profiles.py:29-30, reinstall_vendor_c_socket.py:24-25,
  rename_profile_shortcuts.py:25-28, repin_system_profile.py:31-34 (IPC GET_SYSTEM_PROFILES/SP_PIN/SP_UNPIN with file
  fallback on None/UNKNOWN :46), remove_vendor_c_socket.py:314-315, verify_and_notify.py:38 (profile gate), :420;
  tools/ui_shot.py:90, tools/overview_shot.py.
- outside the repo: generated proxys/Claude_Socket_*.bat and C:\MyFiles\Proxy\*.bat run
  `C:\MyFiles\vless2socks\vendor_c_sync.py --port N` (IPC SP_SET_EMAIL, file fallback);
  C:\myFiles\mainSkill-claude\tools\freshest.py reads system_profiles.json and vendor_c_active.json as files
  => the file stays at APP_DIR.
- tests: tests/__init__.py:78-80, 103-121; test_system_profiles, test_profile_tails, test_profile_delete,
  test_wsl_gui_update, test_vendor_c_accounts, test_claude_accounts, test_wslcli, test_vendor_desktop_shortcuts,
  test_profiles_console, test_profiles_cards, test_service_names_order (mixed), test_chrome_launch:34-39;
  GUI tests using system_profiles_data / _sp_*: test_system_profile_gui (24), test_system_profile_ipc (9),
  test_mod_cards_gui (7), test_sp_upkeep (8), test_vendor_c_line (6), test_bridge_setup:135-139,224-228,
  test_ip_history:94-100,141-144,195-198, test_main_proxy_bridge:185-200, test_workspaces,
  test_proxy_groups:145-190 (copied VlessApp method names incl. ~60 `_sp_*`), test_telegram_proxy_dispatcher.

### 1.3 gui.py by purpose
| # | Purpose | Where |
|---|---|---|
| G1 | data load + file watch | _load_saved_data 5793-5809; _load_system_profiles 5811-5821; SP_WATCH_MS, _sp_stamp, _sp_reload_from_disk, _sp_watch_file 5823-5862; manual_refresh_ui 5864-5869; _link_profile_sids 5871-5879 |
| G2 | proxy-tab node line / badges | ProxyInstance.refresh_sp_lock 1111-1140; 1565-1569; _on_system_proxy_toggled 1056-1068; _set_badge_label 10283-10291; vendor_c_display 853-871 |
| G3 | overview proxy-card profile badges/line | _card_model 6647-6657, 6703-6706; "…" 6693; service_name_lines 6873-6896 |
| G4 | pin protection | _route_lock_reason 1073-1076; _confirm_pinned_url_change 1078-1109; set_system_proxy 1033-1037; guards 3299, 3386, 3728, 4103-4105; delete_proxies_flow 9638-9642; _sp_lock_reason 7908-7911; _sp_profile_of 7555-7559 |
| G5 | upkeep of pinned nodes | constants 427-429; _poll_loop 13039-13042; _sp_upkeep_nodes 13046-13055; _sp_upkeep 13057-13078; _sp_rotate_bridges 13080-13125 |
| G6 | watcher | no coupling |
| G7 | RestartServices | execute_restart_services 12231+ (no coupling); mod has its own WSL restart (profiles_console 458-466, 731-763) |
| G8 | backup | backup_manager.create_backup_archive 169-198; restore 285-289; gui _restore_specific_backup 11121-11170 |
| G9 | overview section / legacy | _sp_rows 7271-7298; placement 6551-6588 (SP_PIN_TOP_KEY); SP_CARD, _sp_node, _node_by_port, _sp_installed, _node_card_part 6735-6800 (keep _node_by_port, _node_card_part); _sp_card_model 6802-6849; _sp_open_component 6851-6870; topology "Vendor C" 7210-7219; category count 5029-5030; _sp_card_keys_for/_sp_card_models_for 7432-7452 (+6448, 6478-6485); _sp_title, _sp_node_line, _sp_error, _sp_change 7561-7598 |
| G10 | mod cards (stage 3) | 7300-7553 (_mod_* ...), context menu 9332-9345 |
| G11 | dialogs | _sp_create 7600-7624; tails 7626-7669; _sp_prompt_rename 7671; _sp_prompt_logical 7681; _sp_set_logical 7693-7730; _sp_set_email 7732; _sp_set_manual_ip 7743; _sp_delete 7754-7784; _open_sp_context_menu 7786-7830; _sp_unpin_flow 7878-7906; _sp_repin_candidates/_sp_node_desc 7913-7921; _open_repin_modal 7923-8099; _sp_target_text 8101-8108; _open_sp_picker 8110-8236 (SP_PICK_PAGE 420); show_service_names(None,pid) 6898-6918 |
| G12 | proxy-card menu profile items | _add_sp_node_menu 7832-7862 (call 9391-9392); _sp_pin 7864-7876 |
| G13 | Chrome for a profile | open_chrome_for_profile 6928-6936 |
| G14 | selection + bulk | _selected_sp 6347, 6521-6523, 9052, 9083, 9086-9097, 9155; bulk buttons 6385-6392, 8706-8707, 8729, 9186-9196; _sp_node_text 9099-9107; open_profile_delete 9109-9117; update_wsl_gui 9119-9128 |
| G15 | drag order of profile cards | on_card_reorder 8278-8288 |
| G16 | options | _on_sp_pin_top_toggled 10313-10318 (stays); _on_vendor_desktop_toggled 10320-10324 + checkbox 10551-10563 (moves); console autostart checkbox 10542-10550 (generic); tails panel 10790-10882 (moves) |
| G17 | tray | 12465-12466 |
| G18 | IPC | _ipc_on_refresh 12674-12680; _sp_refresh_views 12682-12688; _ipc_on_command 12690-12723; _ipc_ip_fields 12725-12737 + _ipc_node_on_bridge 12739-12758 (stay, node API); _ipc_sp_apply 12760-12816 |
| G19 | mod autostart | 5745-5749 (generic) |
| G20 | tabs | profiles_frame 6036-6037, 6094 (compat attr, stays) |

## 2. Target per group
- G1 → mod owns system_profiles.json (load, 2 s mtime watch, link sids with NODE_LIST, tails recheck). Host ⟳ sends REFRESH to reachable mods.
- G2/G3 → generic **node tags** (MOD_NODE_TAGS): per port `label` (proxy tab + card ports text), `badges`, `links` ("…" menu lines); `default` entry for flagged nodes without an entry. vendor_c_display and gui.py:75-93 deleted.
- G4 → tag `protected` (reason). `_route_lock_reason` → `app._node_lock_reason(inst)` = first non-empty protected over all mods' tags (live or cached). Generic text `t("node_ip_change_warn", name, reason)`. `refresh_sp_lock` → `refresh_route_lock`. Guards stay.
- G5 → tag `keep_fresh: true`; `_tagged_upkeep` / `_tagged_upkeep_nodes`; `_sp_rotate_bridges` body → `_rotate_bridges`; constants `FRESH_UPKEEP_PERIOD_S` …
- G6 no change.
- G7 → mod→host IPC `SERVICES_RESTART <wsl|work|system|telegram>` (host lock + HUD; mod falls back to local WSL restart when host is down); host→mod `EVENT services_restarted {"which":[...]}`.
- G8 → manifest `backup_files`; backup_manager packs/restores their union, archive manifest `"mod_files"`; after restore host sends `EVENT backup_restored {}`.
- G9 → legacy removed. Host draws mod sections live or cached+stale (§3). Topology from section `topology.label` (host counts cards whose node is running, healthy, below failure threshold). Category count = cards of the section whose key == category id.
- G10 → generic: `_mod_card_key` always `("mod", mod_id, key)`, SP_CARD removed; `_mod_host_action` only `node.*` and `view.section`.
- G11 → mod process: `mods/profiles/dialogs.py`.
- G12 → tag `menu` items appended after the flag checkbuttons (9391); kind mod gets `[port, x_root, y_root]` appended.
- G13 → mod (profiles_console.open_chrome exists :447); `port_of_profile` → mods/profiles/system_profiles.py.
- G14 → host generic: `self._selected_mod: dict[mod_id, set[key]]`, `_mod_visible_keys`; section `bulk_actions: [BUTTON + min_selected]` shown in the selection bar while ≥1 card of that mod checked; kind mod gets `[keys_in_display_order]` appended. bulk_wsl_gui_btn / bulk_sp_delete_btn deleted.
- G15 → section `reorder_action`; on drop inside a mod section host turns ⇅ off and sends the action + `[keys_in_new_order]`.
- G16 → desktop shortcuts + tails window move to the mod window (⚙ menu); setting key `vendor_desktop_shortcuts` unchanged. Autostart checkbox generic on each mod page (manifest autostart_setting); CONSOLE_AUTOSTART_KEY removed. SP_PIN_TOP_KEY stays (layout "Разделы модов над списком", key `sp_pin_top`).
- G17 → tray submenu "🎛 Моды", one item per enabled mod; `open_profiles_console` stays as one-line alias.
- G18 → manifest `ipc_commands` relay; host forwards those lines to the mod; NODE_SET_ON_BRIDGE stays host; new node API (§5.0). `_ipc_sp_apply` deleted.
- G19 → manifest `"service": true`: host starts the mod with `--background` at start (+1.5 s after IPC server) when enabled and not running.

## 3. Data ownership & migration
- system_profiles.json and logs/profile_tails.log stay at APP_DIR. No format change, no migration.
- Only the mod writes the file while it runs (exceptions: external scripts' file fallback when IPC answers UNKNOWN/None). Mod: every change = load → change → atomic save; no long-lived copy written back; 2 s mtime poll re-pushes cards and tags.
- Host cache, written atomically on every changed push, loaded at start for every INSTALLED mod (enabled or not); broken cache ignored with a log line:
  `APP_DIR/runtime/mods/<id>/node_tags.json` and `.../cards.json` = `{"saved_at": <epoch s>, "data": <parsed push>}`.
- Cards: live while push < LIVE_SECONDS (45). Not live → cached section drawn (node part live as usual) + hint `t("mod_stale_hint", name, time=HH:MM)` + header button "▶ Запустить" (host-internal → open_mod). Actions stay clickable.
- Node tags NEVER expire: label/badges/links/menu/protected stay until the same mod pushes a new complete set (a port missing from a new push loses its tags = unpin). `keep_fresh` only while the mod is live.
- Mod rule: push MOD_NODE_TAGS only after a successful load of the store; on a store error push cards with hint and NO tags. `"complete": true` required, host refuses pushes without it.
- Mod installed but not running: pins stay protected (cache), cached cards + stale hint. Kind-mod action: host bg thread → ACTION; if PING fails → `mod_host.ensure_running` (start with `--background`, PING every 0.3 s up to 8 s) → deliver; else log + `t("mod_not_answering", name)`. Relayed IPC from scripts: host replies `UNKNOWN` at once (no start) → scripts fall back to the file. Upkeep of tagged nodes pauses.
- Mod not installed: caches kept on disk but ignored; no section, tags, protection, relay; profiles view shows `t("mods_none")`. Backups include system_profiles.json only if some installed mod lists it; old archives still restore it only when listed.
- Mod disabled (`mods_disabled`): like installed-not-running (caches honoured), not auto-started, actions show "мод выключен".

## 4. Card actions (stage-3 whitelist → stage 4)
| stage-3 host cmd | stage 4 | mod action id / args (host-appended in *italics*) |
|---|---|---|
| sp.create | mod | `create` [] |
| sp.logical | mod | `logical` [pid] |
| sp.rename | mod | `rename` [pid] |
| sp.set_email | mod | `set_email` [pid, *text*] |
| sp.set_manual_ip | mod | `set_manual_ip` [pid, *text*]; badge edit `"validate": "ip"`: host checks synchronously (empty or ipaddress.ip_address); invalid on Enter → `t("sp_err_bad_ip")`, editor stays; on blur cancel |
| sp.open_component | mod | `open_component` [pid, kind] |
| sp.service_names | mod | `service_names` [pid] (mod pops at winfo_pointerxy) |
| sp.chrome | mod | `chrome` [pid] |
| sp.repin | mod | `repin` [pid] |
| sp.context_menu | mod | `context_menu` [pid, *x_root*, *y_root*] |
| node.copy_ip | host | [port] |
| node.bridge_setup | host | [port] |
| (new) view.section | host | [section_key] → set_overview_view_mode(proxy_groups.group_view_mode(key)) |
| (new) node.show | host | [port] → _jump_to_instance |
`mod_cards.HOST_COMMANDS = {"node.copy_ip": (1,), "node.bridge_setup": (1,), "node.show": (1,), "view.section": (1,)}`; any `sp.*` refused with a log line.
Section-level mod actions: `reorder` [*keys*], `bulk_update_wsl_gui` [*keys*], `bulk_delete` [*keys*]. Node-menu: `node_menu` [*port, x, y*], `unpin` [pid].
Inline edits of kind mod: host ends the edit on Enter/blur (returns True) after optional validate; result comes with the next push; on refusal the mod shows its messagebox and re-pushes the old value.
Foreground (Windows): before sending ACTION the host calls `ctypes.windll.user32.AllowSetForegroundWindow(-1)` on the Tk thread; mod dialogs/popups use a small transient toplevel at the pointer + deiconify/lift/focus_force before tk_popup.

## 5. Work packages

### 5.0 Frozen interfaces
**Manifest** (MOD_API_VERSION 1 → 2; api-1 manifests still load; new fields optional):
```json
{ "service": true,
  "backup_files": ["system_profiles.json", "logs/profile_tails.log"],
  "ipc_commands": ["GET_SYSTEM_PROFILES","SP_SET_EMAIL","SP_PIN","SP_UNPIN","SP_SET_NAME","SP_SET_ORDER","SP_CHECK_IP","SP_CHECK_IP_BRIDGE","SP_DELETE"] }
```
backup_files: relative to APP_DIR, "/" separators, no "..", no drive/absolute — invalid entry → manifest invalid.
ipc_commands: `[A-Z][A-Z0-9_]*`; names the host handles itself are ignored with a warning; first mod by id wins a clash.
ModManifest gains `service: bool`, `backup_files: tuple[str,...]`, `ipc_commands: tuple[str,...]`.

**mod_host.py additions**
```python
def launch_command(m, frozen=None, executable=None, extra: Sequence[str] = ()) -> list[str]
def request_control(m, line: str, timeout: float = 30.0) -> Optional[str]      # whole one-line reply (<= 4 MB)
def ensure_running(m, popen=subprocess.Popen, wait=time.sleep, timeout=8.0) -> bool   # PING, else start ["--background"], wait PING
def backup_files(mods=None) -> list[str]            # union over installed mods, validated, sorted
def relay_table(mods=None) -> dict[str, ModManifest]
def runtime_dir(mod_id) -> Path                     # APP_DIR/runtime/mods/<id>
```
run_mod_in_process passes the remaining argv: `sys.argv = [entry, *rest]` (`vless2socks.exe --mod profiles --background`).

**Mod control protocol additions** (mod port; one connection = one thread in the mod; long work never blocks PING)
- `IPC <original line>` → the same JSON reply the host used to give; unknown → `UNKNOWN`.
- `EVENT <name> <json>` → `OK` (backup_restored, services_restarted; unknown names ignored, still OK).
- REFRESH, ACTION <json>, PING, SHOW, VERSION, QUIT unchanged. ACTION JSON = `{"card": key|null, "id": action_id, "args": [...]}`.
- start flag `--background`: no window, tray only; a second `--background` start while running does nothing.

**Host IPC (10199) additions** — one-line JSON replies; node commands run on the GUI thread via after(0)+Event.wait(15) → `{"ok":false,"error":"gui busy"}`.
| Command | Reply |
|---|---|
| `NODE_LIST` | `{"ok":true,"nodes":[NODE,...]}` in self.instances order |
| `NODE_CHECK_IP <port> [bridge]` | `{"ok":true}` / "no such node" / "node stopped" / "node is not On-Bridge" (logic of SP_CHECK_IP 12774-12783) |
| `NODE_SET_ON_BRIDGE <sid> <0|1>` | unchanged |
| `NODE_SHOW <port>` | raise main window, jump to node; `{"ok":true}` / "no such node" |
| `NODE_BRIDGE_SETUP <port>` | opens BridgeSetupDialog |
| `NODE_START|NODE_STOP|NODE_RESTART <port>` | `{"ok":true,"running":bool}`; stopping a protected node allowed |
| `SERVICES_RESTART <wsl|work|system|telegram>` | `{"ok":true,"started":true}` async with HUD / `{"ok":false,"error":"restart in progress"}` |
| `MOD_NODE_TAGS <mod_id> <json>` | rest-of-line like MOD_CARDS; `{"ok":true}` / error |
| any name in relay_table() | raw line → `request_control(m, "IPC " + line, 30)`; None → `UNKNOWN` |
NODE = `{"sid","port","listen","name","order","running","healthy","transitioning","system_proxy","work_proxy","telegram_proxy","bridge","on_bridge","ip","country","flag"}` + `_ipc_ip_fields` (ip_shown, ip_at, ip_confirmed, bridge part). `listen` and `system_proxy` let the mod pass these dicts to system_profiles.pin / find_node / link_node_sids.
ipc_server.py: commands outside COMMANDS_WITH_ARGS go to new `on_other(name, raw_line) -> Optional[str]` (None → UNKNOWN). SP_* / GET_SYSTEM_PROFILES removed from COMMANDS_WITH_ARGS. SHOW/RESTART/REFRESH/PING unchanged.

**MOD_NODE_TAGS JSON** (pure `mod_nodes.py`, MAX_BYTES 256 KB)
```json
{"api": 2, "mod": "profiles", "rev": 5, "complete": true,
 "nodes": {"1306": {
     "label": "SystemProfile {6} · Profile-6: a@b.c", "label_color": "peach",
     "badges": [{"text": " 🧩 SystemProfile {6} · Profile-6 ", "color": "yellow"}, {"text": " 👤 a@b.c ", "color": "peach"}],
     "links": [["Профиль", "Profile-6"]],
     "protected": "Узел закреплён за SystemProfile {6} · Profile-6",
     "keep_fresh": true,
     "menu": [{"text": "🧩 Открыть профиль", "action": {"kind":"host","cmd":"view.section","args":["sys:profile"]}},
              {"text": "Открепить профиль", "action": {"kind":"mod","id":"unpin","args":[6]}}]}},
 "default": {"when": "system_proxy",
     "label": "SystemProxy · не привязан", "label_color": "muted",
     "badges": [{"text": " 🧩 SystemProxy · не привязан ", "color": "muted"}],
     "menu": [{"text": "🧩 Привязать к профилю…", "action": {"kind":"mod","id":"node_menu","args":[]}}]}}
```
Colours = mod_cards.COLORS. Several mods on one port: labels joined " · ", badges/menus concatenated by mod id, first `protected` wins. Kind-mod menu actions get `[port, x_root, y_root]` appended.
```python
# mod_nodes.py (no tkinter)
class TagsError(ValueError)
def parse(raw: str, mod_id: str) -> dict
class NodeTagsStore:                    # thread-safe, clock + cache dir injectable
    def __init__(self, cache_root: Path, clock=time.time)
    def load_cached(self, mod_ids) -> None
    def put(self, mod_id, data) -> bool  # True when changed; writes cache atomically
    def for_port(self, port: int, flags: dict) -> list[tuple[str, dict]]   # (mod_id, entry incl. default)
    def lock_reason(self, port, flags) -> str
    def live(self, mod_id) -> bool       # push younger than LIVE_SECONDS
    def keep_fresh_ports(self) -> set[int]   # live mods only
```
mod_cards.CardsStore gains the same cache (`cache_root`, `load_cached`, `cached(mod_id) -> (data, saved_at) | None`).

**MOD_CARDS section additions**: `"topology": {"label": "Vendor C"} | null`, `"reorder_action": ACTION | null`, `"bulk_actions": [BUTTON + {"min_selected": int}]`, `BADGE.edit.validate: "ip" | null`. Host keys always `("mod", mod_id, key)`.

**Host → mod events**: `EVENT backup_restored {}` after _restore_specific_backup; `EVENT services_restarted {"which": [...]}` after execute_restart_services; `REFRESH` to reachable mods on ⟳ and external IPC REFRESH.

**Host libraries mods may import**: vless2socks.* (paths, ipc_server, wsl_restart, session_env), settings_manager, i18n, ordering, service_names (shown_name only), chrome_launch, proxy_groups (constants), macui, tooltip, entry_clipboard. The host imports nothing from mods/.

### 5.A Package A — host
Files: gui.py, mod_host.py, mod_cards.py, NEW mod_nodes.py, vless2socks/ipc_server.py, backup_manager.py, chrome_launch.py (drop import + port_of_profile), service_names.py (drop PROFILE_PREFIX, profile_sid), proxy_groups.py / overview_view.py only if needed, i18n.py (ALL new keys for A and B; must NOT delete sp_*/tails_*/opt_vendor_desktop_shortcuts* keys — the mod reads them), tray_widget.py if the tray submenu lives there.
1. mod_nodes.py; caches in CardsStore; mod_host additions; ipc_server.on_other.
2. gui.py delete: G1, G11, G12 (except generic hook), G13, G14 sp parts, G15 sp branch, moved G16 parts, G18 sp parts, legacy _sp_rows/_sp_card_model, vendor_c_display, imports 44-55 and 75-93, SP_PICK_PAGE, CONSOLE_AUTOSTART_KEY.
3. gui.py add: node tags store + use in G2/G3/G4/G5; generic mod sections live/cached-stale; view.section, node.show; per-mod selection/bulk/reorder; topology from sections; node API, relay, SERVICES_RESTART; events; ensure_running for `service` mods at start; per-mod autostart checkbox on the mod page; tray "🎛 Моды" submenu.
   Renames (C needs them for test_proxy_groups): refresh_sp_lock→refresh_route_lock, _sp_lock_reason→_node_lock_reason, _sp_upkeep*→_tagged_upkeep*, _sp_rotate_bridges→_rotate_bridges.
4. backup_manager: create_backup_archive(extra_files=None) defaults to mod_host.backup_files(), writes manifest["mod_files"]; restore extracts manifest.mod_files ∪ mod_host.backup_files() with zip-slip check (resolved path under ROOT_DIR); remove SYSTEM_PROFILES_FILE, TAILS_LOG_*.
5. Rule: the Tk thread never blocks on a mod (send_control / request_control / ensure_running only in bg threads).

### 5.B Package B — mod "profiles"
Files: mods/profiles/** plus `git mv` root → mods/profiles/ of system_profiles.py, profile_tails.py, profile_delete.py, vendor_c_accounts.py, claude_accounts.py, wsl_gui_update.py.
1. git mv; vendor_c_accounts.py: APP_DIR bootstrap instead of VLESS2SOCKS_DIR (:23-25), inserted after MOD_DIR. Add profile_sid + PROFILE_PREFIX to system_profiles.py, and port_of_profile (ChromeLaunchError-compatible errors).
2. NEW store.py: create (free id + quick_scan + lock_id, gui 7600-7624), set_logical + rename_shortcuts (7693-7730), set_email_manual / set_manual_ip / set_name / set_positions, pin (validated with NODE_LIST), unpin / delete (after running_set_processes), tails check/done/recheck (7626-7669), link_node_sids at start. load→change→save, then wake pushers. `handle_ipc(line) -> str` with the same replies as _ipc_sp_apply 12760-12816 (state "cleaning", backup_root, "set is running"+processes, "read-only: <error>"). GET_SYSTEM_PROFILES built from store + NODE_LIST in today's shape. SP_CHECK_IP* → NODE_CHECK_IP <port> [bridge].
3. NEW host_api.py: clients for NODE_LIST, NODE_CHECK_IP, NODE_SET_ON_BRIDGE, NODE_SHOW, NODE_BRIDGE_SETUP, SERVICES_RESTART, MOD_CARDS, MOD_NODE_TAGS (send_ipc_request; None = host down).
4. NEW node_tags.py (pure): store + nodes → MOD_NODE_TAGS dict; texts as gui 7561-7572, 6650-6657; protected = t("sp_err_node_locked", title); links [(t("sid_profile"), "Profile-N")]; keep_fresh for every pinned port. Pusher: on change + 15 s heartbeat, never on store error, always complete:true.
5. cards.py: host("sp.*") → mod actions (§4); add reorder_action, bulk_actions (⬆ GUI_WSL min 1, 🗑 min 2), topology {"label":"Vendor C"}, validate "ip"; no service_names.profile_sid.
6. NEW dialogs.py (Tk, mod root as master): ports of _open_repin_modal + _open_sp_picker + _sp_target_text/_sp_node_desc (7913-8236; nodes from NODE_LIST; free = system_proxy and not pinned), _open_sp_context_menu (7786-7830; open node→NODE_SHOW, On-Bridge→NODE_SET_ON_BRIDGE, check IP→NODE_CHECK_IP, bridge→NODE_BRIDGE_SETUP), node popup (7832-7862 attach / create+attach / unpin), rename + logical prompts, _sp_unpin_flow, _sp_delete, service-names popup, tails window (10790-10882). Reuse profile_delete.open_window and wsl_gui_update.run_with_window.
7. profiles_console.py: thread-per-connection control server; IPC/EVENT/ACTION dispatch to store/dialogs (Tk via root.after); --background; data from store + NODE_LIST instead of GET_SYSTEM_PROFILES on 10199; 2 s mtime watch; WSL button → SERVICES_RESTART wsl when host answers else local; ⚙ menu (desktop shortcuts, tails); CardsPusher no longer depends on host GET_SYSTEM_PROFILES.
8. manifest.json: api 2, service true, backup_files, ipc_commands.
9. New mod-only strings in mods/profiles/texts.py (ru/en); existing i18n keys read from host i18n.

### 5.C Package C — tests, docs, external callers, build
Files: tests/**, run_tests.py, MODULES.md, MODS_CONTRACT.md (Stage 4 addendum = §5.0), SYSTEM_PROFILE_SPEC.md / SYSTEM_PROFILE_REPIN_SPEC.md, vless2socks.spec, new_claude/*.py, tools/ui_shot.py, tools/overview_shot.py, root shims vendor_c_sync.py, claude_account_sync.py.
1. External callers: new_claude/*.py insert APP_DIR/mods/profiles at sys.path[0] after the APP_DIR insert; vendor_c_sync.py inserts <its dir>/mods/profiles before `from vendor_c_accounts import main` (must still run as `python C:\MyFiles\vless2socks\vendor_c_sync.py --port N`); tools/* same.
2. vless2socks.spec: MOD_IMPORTS += system_profiles, profile_tails, profile_delete, vendor_c_accounts, claude_accounts, wsl_gui_update, cards, store, host_api, node_tags, dialogs, texts; remove vendor_c_accounts/claude_accounts from host hiddenimports; add mod_nodes, mod_cards.
3. tests/__init__.py: keep path patches; isolate mod_host.runtime_dir / cache root into tmp; patch gui.mod_host.ensure_running to never launch.
4. Moved-module tests keep names/imports (via mods/profiles sys.path). test_chrome_launch loses port_of_profile (→ test_profiles_store).
5. Rewrites: test_system_profile_ipc → test_profiles_store.py (store.handle_ipc with fake host_api) + test_mod_relay.py (host relay → fake mod control server; UNKNOWN when down; host names not relayable; mod calling NODE_LIST during a relayed request does not deadlock). test_system_profile_gui → test_profiles_dialogs.py (withdrawn root) + test_node_tags_gui.py (protected node keeps flag/port, cannot be deleted; label on tab and card; badges; "…" links; menu items with port+pointer; cached tags protect after restart without the mod). test_mod_cards_gui: no fallback; stale cached section with hint and ▶; ("mod", id, key); bulk + reorder; validate ip; sp.* refused. test_sp_upkeep → keep_fresh from live tags. test_vendor_c_line → tag label. test_bridge_setup, test_ip_history, test_main_proxy_bridge, test_workspaces, test_telegram_proxy_dispatcher: helper tests/helpers.py `tag_node(app, port, protected="…", keep_fresh=True)`. test_proxy_groups: method list per A's renames. test_service_names_order split. test_profiles_console / test_profiles_cards: mod actions, --background, IPC/EVENT.
6. New: test_mod_nodes.py, test_mod_host.py additions (v2 fields, backup_files union, relay clash, launch extra, argv), test_backup_mod_files.py (new archive has mod files + mod_files; OLD archive with system_profiles.json + logs/profile_tails.log restores; zip-slip refused), test_host_decoupling.py (AST: host modules import none of the moved modules nor mods/; no root copies; VlessApp has no `_sp_*` attr nor system_profiles_data).
7. Docs: MODULES.md, MODS_CONTRACT Stage 4 addendum, SPEC module paths.

### 5.D Order
A, B, C in parallel against fakes; then integration (full suite, dev app, exe build smoke: `--mod profiles --background`, relay, backup round trip).

### 5.E Risks and checks
1. Accidental unprotect → complete:true, no push on store error, tags never expire; tests in mod_nodes / mod / node_tags_gui; manual: stop the mod, try deleting a pinned node.
2. Host↔mod deadlock / Tk freeze → relay only on IPC threads, mod serves connections in threads; test_mod_relay with callback NODE_LIST; 15 s busy timeout.
3. External scripts/bats → smoke tests from another cwd; vendor_c_sync with host down does not crash; UNKNOWN fallback.
4. Frozen exe → no root copies (test_host_decoupling), spec MOD_IMPORTS; after build: --mod profiles --background, PING 10198, GET_SYSTEM_PROFILES via 10199.
5. Backups → test_backup_mod_files; existing backup tests pass.
6. Mod popups/focus from a background process → AllowSetForegroundWindow + focus_force; manual check by the user.
7. Async inline edits → validate ip; store test set_email equal to detected clears manual label.
8. Selection/reorder/bulk keys change to ("mod","profiles",id) → test_mod_cards_gui.
9. test_proxy_groups method list → renames in 5.A step 3.
10. i18n keys used by the mod must exist → grep test over mods/profiles/*.py vs i18n.TRANSLATIONS["en"].
11. Outside writes while the mod runs → store test: picked up within 2 s, no stale overwrite.

## 6. Size
A ≈ gui.py −1350/+550, mod_nodes +260, mod_host +140, mod_cards +80, ipc_server +40, backup_manager +70/−25 (2.5-3 days of human work).
B ≈ 6 modules moved, store 350, host_api 150, node_tags 150, dialogs 950, texts 60, console +300/−80 (3-3.5 days).
C ≈ new tests ~1300 lines, rewrites ~600, docs ~400 (2-2.5 days). Integration 0.5-1 day.
