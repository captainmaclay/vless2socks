# Mods for vless2socks — contract v2 (stages 1-2 below; addenda: Stage 3 - MOD_CARDS, Stage 4 - v2, which supersedes what it names)

Goal: low coupling. A mod is a SEPARATE PROCESS with its own window. The host (gui.py) knows a mod only
through its manifest and IPC. The host never imports mod code.

## Layout
```
<APP_DIR>/mods/<id>/manifest.json
<APP_DIR>/mods/<id>/main.py          # entry, run as a script (dev) or via runpy inside the frozen exe
<APP_DIR>/mods/<id>/...              # mod's own code
```
APP_DIR = the folder of gui.py (dev) / of vless2socks.exe (frozen). `vless2socks.paths.APP_DIR` already exists.

## manifest.json
```json
{
  "id": "profiles",                       // [a-z0-9_-]+, equals the folder name
  "api": 1,                               // host mod API version the mod was written for
  "version": "1.0.0",
  "name": {"ru": "Профиль", "en": "Profile"},
  "description": {"ru": "...", "en": "..."},
  "icon": "🧩",
  "entry": "main.py",                     // relative to the mod folder
  "control_port": 10198,                  // mod's own single-instance TCP port (line protocol below); optional
  "autostart_setting": "profiles_console_autostart"   // optional: settings.json bool -> host opens the mod at start
}
```
Invalid manifest (bad JSON, missing id/entry/name, id != folder, api > MOD_API_VERSION) -> mod skipped, host logs a warning, never crashes.

## Host module `mod_host.py` (new, root of the project, no tkinter import)
```python
MOD_API_VERSION = 1
MODS_DIR_NAME = "mods"
DISABLED_KEY = "mods_disabled"            # settings.json: list of mod ids switched off

@dataclass(frozen=True)
class ModManifest:
    id: str; api: int; version: str; name: dict; description: dict; icon: str
    entry: str; control_port: Optional[int]; autostart_setting: Optional[str]; dir: Path
    def title(self, lang: str) -> str        # name[lang] or name["en"] or name["ru"] or id
    def entry_path(self) -> Path             # dir / entry

def load_manifest(mod_dir: Path) -> ModManifest          # raises ModError(ValueError) with a reason
def discover(mods_dir: Optional[Path] = None, log=None) -> list[ModManifest]   # sorted by id; broken ones skipped, log(msg) called
def is_enabled(m, settings_get=settings_manager.get_setting) -> bool
def launch_command(m, frozen: Optional[bool] = None, executable: Optional[str] = None) -> list[str]
    # frozen: [sys.executable, "--mod", m.id]
    # dev: [<APP_DIR>/.venv/Scripts/pythonw.exe if exists else sys.executable with python.exe->pythonw.exe, str(m.entry_path())]
def send_control(m, cmd: str, timeout: float = 1.0) -> Optional[str]   # one line to 127.0.0.1:control_port, None if not reachable
def open_mod(m, popen=subprocess.Popen, wait=time.sleep) -> str
    # control_port set and PING == "OK":
    #     VERSION == code_stamp(m) -> SHOW, return "shown"
    #     else QUIT (if != "OK": SHOW, return "shown (old version)"), wait until PING stops (<=3 s), start, return "restarted (newer code)"
    # otherwise start: popen(launch_command(m), cwd=APP_DIR, close_fds=True) -> "started"
def code_stamp(m) -> str                  # str(int(mtime)) of the newest *.py in the mod folder ("0" on error)
def run_mod_in_process(mod_id: str, mods_dir=None) -> int
    # frozen exe "--mod <id>": sys.path.insert(0, str(m.dir)); runpy.run_path(entry, run_name="__main__"); return 0
```

## Mod control protocol (mod's own port, one line in, one line out)
PING -> OK · SHOW -> OK (raise window) · VERSION -> code stamp (same rule as code_stamp) · QUIT -> OK (then exits)

## Host IPC additions (vless2socks/ipc_server.py port 10199, existing line protocol, JSON reply)
- `MOD_HELLO <id> <api>` -> {"ok": true, "host_api": 1, "app_version": "<ver>"}; api > host -> {"ok": false, "error": "api too new"}
- `MOD_LIST` -> {"ok": true, "mods": [{"id","version","api","enabled"}]}
Existing SP_* / GET_SYSTEM_PROFILES commands stay as they are: they are the profiles mod's data API for now.
(Stage 3, NOT now: MOD_CARDS — the mod sends overview card rows, the host draws them.)

## GUI (host)
- Tab "🎛 Моды" -> second row of tabs: one tab per discovered ENABLED mod, text `f"{icon} {title(lang)}"`,
  page = icon, title, description, version, button "Открыть"/"Open" (i18n). Click on the tab (not a drag) -> open_mod.
- Order key in settings "mods_tab_order": ids are "mod:<id>".
- No mods -> the row shows a placeholder page "Моды не установлены" (i18n).
- `self.profiles_frame` stays an attribute = the frame of mod "profiles" when installed (compat), else None-safe.
- Tray item / autostart: through mod_host.open_mod of mod "profiles" when installed; nothing if missing.
- `--mod <id>` in argv (frozen) -> mod_host.run_mod_in_process(id). Old `--profiles-console` -> same as `--mod profiles`.
- gui.py must NOT `import profiles_console` any more.

## Profiles mod (stage 2)
`mods/profiles/` = manifest above + main.py + profiles_console.py moved here (git mv).
profiles_console keeps using host modules (system_profiles, settings_manager, ...) by adding APP_DIR to sys.path —
allowed for now (stage 4 moves them). Its HERE (used for .venv, v2s.ico, gui.py) must point to APP_DIR, not the mod folder.
console_command()/open_console() in the console become thin wrappers or are removed — the host uses mod_host.

---

# Stage 3 — MOD_CARDS: the mod sends overview cards, the host draws them (contract v1, addendum)

Principle: the MOD owns the profile part of a card (name, order, badges, buttons, section header);
the HOST owns the proxy-node part and fills it in LIVE at every redraw from the card's `node_port`
(status dot, "SystemProxy: <node> :<port> ...", geo, globe, bridge). So node status changes show at once,
as today, and the mod pushes only when profile data changes.

## Push: mod -> host IPC (port 10199, one line)
`MOD_CARDS <mod_id> <json>`  -> `{"ok": true}` | `{"ok": false, "error": "..."}`
The mod pushes on every change of its data AND at least every 15 s (heartbeat; same JSON is fine).
Host considers the mod's cards LIVE while the last push is younger than 45 s; otherwise it falls back to the
legacy built-in SystemProfile rows (`_sp_rows`) — the legacy path stays until stage 4 and is the safety net.

## Host -> mod (mod control port, one line)
`REFRESH` -> `OK`: the host changed data the mod shows (after any SP_* change, repin, rename...) — the mod
re-reads (GET_SYSTEM_PROFILES) and pushes MOD_CARDS soon (<1 s).
`ACTION <json>` -> `OK`: a card action of kind "mod" was clicked: {"card": key, "id": action_id, "args": [...]}.

## JSON (UTF-8, one line, <= 256 KB)
```json
{
  "api": 1, "mod": "profiles", "rev": 17, "lang": "ru",
  "section": {
    "key": "profiles",                       // section id; profiles mod uses proxy_groups.PROFILE_CATEGORY_ID
    "icon": "🧩", "name": "Профили (SystemProfile)", "count_text": "(8)",
    "button": BUTTON | null,                 // header button, e.g. "+ Профиль"
    "hint": "text" | null,                   // shown under the header (empty list / store error)
    "cards": [CARD, ...]                     // in display order
  }
}
CARD = {
  "key": "6",                                // unique in the section (profiles: profile id as string)
  "order_text": "{6}", "order_action": ACTION|null,
  "name": "Profile-6", "rename_action": ACTION|null,
  "node_port": 1306 | null,                  // host fills dot / node line / geo / globe / bridge from this node
  "node_label": "SystemProxy",               // prefix of the node line ("SystemProxy: <node> :<port>")
  "no_node_text": "не привязан" ,            // node line when node_port is null or no such node
  "badges": [BADGE, ...],
  "buttons": [BUTTON, ...],
  "select": "6" | null,                      // selection-mode checkbox id (profiles: profile id) or null
  "context_action": ACTION|null              // right click on the card
}
BADGE  = {"text": " 👤 a@b.c ", "color": "peach|muted|text|green|yellow|red|blue",
          "action": ACTION|null,             // click
          "edit": {"value": "a@b.c", "action": ACTION} | null}   // double-click inline edit; new text appended to args
BUTTON = {"text": "Chrome", "short": "◎"|null, "name": "sp_chrome", "enabled": true,
          "style": "control|accent", "action": ACTION}
ACTION = {"kind": "host", "cmd": "<whitelisted>", "args": [...]}
       | {"kind": "mod",  "id": "<mod's own action id>", "args": [...]}
```
Colors are semantic names; the host maps them to its palette (unknown -> "text").

## Host command whitelist (kind "host"), args as JSON values
| cmd | args | host method today |
|---|---|---|
| sp.create | [] | _sp_create |
| sp.logical | [pid] | _sp_prompt_logical |
| sp.rename | [pid] | _sp_prompt_rename |
| sp.set_email | [pid, text] (+blur handled by host) | _sp_set_email |
| sp.set_manual_ip | [pid, text] | _sp_set_manual_ip |
| sp.open_component | [pid, "cli"/"gui"/"wslcli"] | _sp_open_component |
| sp.service_names | [pid] | show_service_names(None, pid) |
| sp.chrome | [pid] | open_chrome_for_profile |
| sp.repin | [pid] | _open_repin_modal |
| sp.context_menu | [pid] (+ pointer pos by host) | _open_sp_context_menu |
| node.copy_ip | [port] | copy_proxy_ip(node) |
| node.bridge_setup | [port] | open_bridge_setup(node) |
Unknown cmd / bad args -> ignored with a log line, never an exception into Tk.
Selection: card "select" id from mod "profiles" maps to the existing `_selected_sp` / `_on_sp_selected(int(id))`.

## Host module `mod_cards.py` (new, no tkinter, pure)
```python
MAX_BYTES = 256 * 1024
LIVE_SECONDS = 45
class CardsError(ValueError)
def parse(raw: str, mod_id: str) -> dict                 # validates schema, returns the normalized dict; raises CardsError
class CardsStore:                                        # thread-safe; clock injectable
    def __init__(self, clock=time.monotonic)
    def put(self, mod_id, data) -> bool                  # True when content changed (rev or JSON differs)
    def live(self, mod_id) -> Optional[dict]             # None when never pushed or older than LIVE_SECONDS
HOST_COMMANDS: dict[str, tuple[int, ...]]                 # cmd -> allowed arg counts (before host-appended text)
def check_action(action: dict) -> tuple[str, str, list]  # ("host"|"mod", cmd_or_id, args); raises CardsError
def color(name: str, palette: dict) -> str               # semantic -> hex, unknown -> palette["text"]
```
gui.py turns a live section into HeaderModel/CardModel (overview_view.py) and binds actions; the node part
is computed by the SAME code as today's `_sp_card_model` (refactor it into a helper used by both paths so the
two paths draw the node part identically).

---

# Stage 4 — SystemProfile leaves the host: generic node tags, node API, IPC relay, mod backup files (contract v2, addendum)

Source: MODS_STAGE4_PLAN.md §5.0 (frozen interfaces). After stage 4 gui.py, backup_manager.py and every other host
module import none of `system_profiles`, `profile_tails`, `profile_delete`, `vendor_c_accounts`, `claude_accounts`,
`wsl_gui_update` (they live in `mods/profiles/`). No `_sp_*` methods, no `system_profiles_data`, no legacy `_sp_rows`
fallback, no `sp.*` card commands in the host. The host imports nothing from `mods/`.
The stage-3 sentences "falls back to the legacy built-in SystemProfile rows" and "Existing SP_* / GET_SYSTEM_PROFILES
commands stay as they are" are superseded by this addendum.

## Manifest (MOD_API_VERSION 1 -> 2; api-1 manifests still load; new fields optional)
```json
{ "service": true,
  "backup_files": ["system_profiles.json", "logs/profile_tails.log"],
  "ipc_commands": ["GET_SYSTEM_PROFILES","SP_SET_EMAIL","SP_PIN","SP_UNPIN","SP_SET_NAME","SP_SET_ORDER","SP_CHECK_IP","SP_CHECK_IP_BRIDGE","SP_DELETE"] }
```
- `service`: host starts the mod with `--background` at start (+1.5 s after the IPC server) when enabled and not running.
- `backup_files`: relative to APP_DIR, "/" separators, no "..", no drive/absolute — an invalid entry makes the manifest invalid.
- `ipc_commands`: `[A-Z][A-Z0-9_]*`; names the host handles itself are ignored with a warning; on a clash the first mod by id wins.
- `ModManifest` gains `service: bool`, `backup_files: tuple[str, ...]`, `ipc_commands: tuple[str, ...]`.

## mod_host.py additions
```python
def launch_command(m, frozen=None, executable=None, extra: Sequence[str] = ()) -> list[str]
def request_control(m, line: str, timeout: float = 30.0) -> Optional[str]      # whole one-line reply (<= 4 MB)
def ensure_running(m, popen=subprocess.Popen, wait=time.sleep, timeout=8.0) -> bool   # PING, else start ["--background"], wait PING
def backup_files(mods=None) -> list[str]            # union over installed mods, validated, sorted
def relay_table(mods=None) -> dict[str, ModManifest]
def runtime_dir(mod_id) -> Path                     # APP_DIR/runtime/mods/<id>
```
`run_mod_in_process` passes the remaining argv: `sys.argv = [entry, *rest]` (`vless2socks.exe --mod profiles --background`).

## Mod control protocol additions (mod port; one connection = one thread in the mod; long work never blocks PING)
- `IPC <original line>` -> the same JSON reply the host used to give; unknown -> `UNKNOWN`.
- `EVENT <name> <json>` -> `OK` (`backup_restored`, `services_restarted`; unknown names ignored, still OK).
- `REFRESH`, `ACTION <json>`, `PING`, `SHOW`, `VERSION`, `QUIT` unchanged. ACTION JSON = `{"card": key|null, "id": action_id, "args": [...]}`.
- start flag `--background`: no window, tray only; a second `--background` start while running does nothing.

## Host IPC (10199) additions
One-line JSON replies; node commands run on the GUI thread via after(0)+Event.wait(15) -> `{"ok":false,"error":"gui busy"}`.

| Command | Reply |
|---|---|
| `NODE_LIST` | `{"ok":true,"nodes":[NODE,...]}` in self.instances order |
| `NODE_CHECK_IP <port> [bridge]` | `{"ok":true}` / "no such node" / "node stopped" / "node is not On-Bridge" |
| `NODE_SET_ON_BRIDGE <sid> <0\|1>` | unchanged |
| `NODE_SHOW <port>` | raise main window, jump to node; `{"ok":true}` / "no such node" |
| `NODE_BRIDGE_SETUP <port>` | opens BridgeSetupDialog |
| `NODE_START\|NODE_STOP\|NODE_RESTART <port>` | `{"ok":true,"running":bool}`; stopping a protected node allowed |
| `SERVICES_RESTART <wsl\|work\|system\|telegram>` | `{"ok":true,"started":true}` async with HUD / `{"ok":false,"error":"restart in progress"}` |
| `MOD_NODE_TAGS <mod_id> <json>` | rest-of-line like MOD_CARDS; `{"ok":true}` / error |
| any name in `relay_table()` | raw line -> `request_control(m, "IPC " + line, 30)`; None -> `UNKNOWN` |

NODE = `{"sid","port","listen","name","order","running","healthy","transitioning","system_proxy","work_proxy",
"telegram_proxy","bridge","on_bridge","ip","country","flag"}` + `_ipc_ip_fields` (ip_shown, ip_at, ip_confirmed, bridge part).
`listen` and `system_proxy` let the mod pass these dicts to system_profiles.pin / find_node / link_node_sids.

ipc_server.py: commands outside COMMANDS_WITH_ARGS go to the new `on_other(name, raw_line) -> Optional[str]`
(None -> `UNKNOWN`). SP_* / GET_SYSTEM_PROFILES are removed from COMMANDS_WITH_ARGS (they are relayed to the mod).
SHOW / RESTART / REFRESH / PING unchanged. Relayed IPC from scripts while the mod is down: the host replies `UNKNOWN`
at once (no start) and the scripts fall back to the file.

## MOD_NODE_TAGS JSON (pure `mod_nodes.py`, MAX_BYTES 256 KB)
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
- Colours = `mod_cards.COLORS`. Several mods on one port: labels joined " · ", badges/menus concatenated by mod id,
  first `protected` wins. Kind-mod menu actions get `[port, x_root, y_root]` appended.
- `label` -> proxy-tab node line and card ports text; `badges` -> badges; `links` -> "…" menu lines;
  `protected` -> lock reason (`app._node_lock_reason(inst)`, generic text `t("node_ip_change_warn", name, reason)`);
  `keep_fresh` -> upkeep of the node (`_tagged_upkeep`), honoured only while the mod is live;
  `menu` -> items appended after the flag checkbuttons of the proxy-card menu.
- `"complete": true` is required; the host refuses pushes without it. A port missing from a new complete push loses
  its tags (= unpin). Node tags NEVER expire: label/badges/links/menu/protected stay until the same mod pushes a new
  complete set. The mod pushes tags only after a successful load of its store; on a store error it pushes cards with a
  hint and NO tags.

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
`mod_cards.CardsStore` gains the same cache (`cache_root`, `load_cached`, `cached(mod_id) -> (data, saved_at) | None`).

## Host caches and a mod that is not running
`APP_DIR/runtime/mods/<id>/node_tags.json` and `.../cards.json` = `{"saved_at": <epoch s>, "data": <parsed push>}`,
written atomically on every changed push, loaded at start for every INSTALLED mod (enabled or not); a broken cache is
ignored with a log line. Cards are live while the last push < LIVE_SECONDS (45); otherwise the cached section is drawn
(node part live as usual) with the hint `t("mod_stale_hint", name, time=HH:MM)` and a header button "▶ Запустить"
(host-internal -> open_mod); actions stay clickable. A kind-mod action while the mod is down: host bg thread -> PING
fails -> `mod_host.ensure_running` (start with `--background`, PING every 0.3 s up to 8 s) -> deliver; else log +
`t("mod_not_answering", name)`. Upkeep of tagged nodes pauses while the mod is not live.
Mod not installed: caches kept on disk but ignored; no section / tags / protection / relay.
Mod disabled (`mods_disabled`): like installed-not-running (caches honoured), not auto-started.
Rule: the Tk thread never blocks on a mod (send_control / request_control / ensure_running only in bg threads).

## MOD_CARDS section additions
`"topology": {"label": "Vendor C"} | null`, `"reorder_action": ACTION | null`,
`"bulk_actions": [BUTTON + {"min_selected": int}]`, `BADGE.edit.validate: "ip" | null`,
`"hint_always": bool` (default false: a section without cards shows its hint only on its own tab; true - also in the
common list, for errors).
Host card keys are always `("mod", mod_id, key)`. The stage-3 `sp.*` host commands are gone:
`mod_cards.HOST_COMMANDS = {"node.copy_ip": (1,), "node.bridge_setup": (1,), "node.show": (1,), "view.section": (1,)}`;
any `sp.*` is refused with a log line.

| stage-3 host cmd | stage 4 | mod action id / args (host-appended in *italics*) |
|---|---|---|
| sp.create | mod | `create` [] |
| sp.logical | mod | `logical` [pid] |
| sp.rename | mod | `rename` [pid] |
| sp.set_email | mod | `set_email` [pid, *text*] |
| sp.set_manual_ip | mod | `set_manual_ip` [pid, *text*]; badge edit `"validate": "ip"`: host checks synchronously (empty or ipaddress.ip_address); invalid on Enter -> `t("sp_err_bad_ip")`, editor stays; blur cancels |
| sp.open_component | mod | `open_component` [pid, kind] |
| sp.service_names | mod | `service_names` [pid] |
| sp.chrome | mod | `chrome` [pid] |
| sp.repin | mod | `repin` [pid] |
| sp.context_menu | mod | `context_menu` [pid, *x_root*, *y_root*] |
| node.copy_ip | host | [port] |
| node.bridge_setup | host | [port] |
| (new) view.section | host | [section_key] -> set_overview_view_mode(proxy_groups.group_view_mode(key)) |
| (new) node.show | host | [port] -> _jump_to_instance |

Section-level mod actions: `reorder` [*keys*], `bulk_update_wsl_gui` [*keys*], `bulk_delete` [*keys*].
Node-menu mod actions: `node_menu` [*port, x, y*], `unpin` [pid].
Inline edits of kind mod: the host ends the edit on Enter/blur after the optional validate; the result comes with the
next push; on refusal the mod shows its messagebox and re-pushes the old value.
Before sending ACTION the host calls `ctypes.windll.user32.AllowSetForegroundWindow(-1)` on the Tk thread (Windows).

## Host -> mod events
`EVENT backup_restored {}` after _restore_specific_backup; `EVENT services_restarted {"which": [...]}` after
execute_restart_services; `REFRESH` to reachable mods on ⟳ and on external IPC REFRESH.

## Backups
`backup_manager.create_backup_archive(extra_files=None)` defaults to `mod_host.backup_files()` and writes
`manifest["mod_files"]`; restore extracts `manifest.mod_files ∪ mod_host.backup_files()` with a zip-slip check
(resolved path under ROOT_DIR). system_profiles.json and logs/profile_tails.log stay at APP_DIR (no format change,
no migration).

## Ports (environment)
`V2S_IPC_PORT` overrides the host IPC port (default 10199), `V2S_MOD_PORT_<ID>` the control port of a mod (`<ID>` = mod id
in upper case, anything but A-Z 0-9 as `_`; `V2S_MOD_PORT_PROFILES`, default = manifest `control_port`). Read once at
start by the host, the mods and the scripts; a mod started by the host inherits them. A bad value is an error, never a
fall back to the default: a run meant to be isolated must not reach the running app. Bad `V2S_MOD_PORT_*` = invalid
manifest. `tests/__init__.py` gives every test run free ports this way. With `V2S_IPC_PORT` set the app also leaves the
shared Windows autostart entry alone (`autostart.apply`).
An isolated run of the exe = a copy in an empty folder (its data is next to the exe) + both variables + a `settings.json`
written beforehand: `force_port_takeover`, `autostart_proxies`, `wsl_watchdog_enabled`, `wsl_watchdog_auto_recover`,
`profiles_console_autostart` false, `start_minimized_tray` true. Not fully isolated: the default "System Proxy" node on
1015 is added to the copy's list (never start it), and C:\MyFiles\Proxy and WSL are shared with the working app.

## Host libraries mods may import
vless2socks.* (paths, ipc_server, wsl_restart, session_env), settings_manager, i18n, ordering, service_names
(shown_name only), chrome_launch, proxy_groups (constants), macui, tooltip, entry_clipboard. The host imports nothing from mods/.

---

# Mod apps (Applications) - TUN for applications (06.11.2026)

Purpose: the old per-proxy "TUN для приложений" (proxy tab field + Overview submenu) moves into the mod `apps`.
The TUN itself stays the same (`vless2socks/app_tun.py`): ONE mihomo with a TUN adapter, rules
`PROCESS-NAME,<exe>,<target>` -> local SOCKS5 proxies of vless2socks, everything else `MATCH,out` direct through the
previous egress. What is new: programs are grouped into logical instances, every program has its own logical proxy
group with fallback, a Watcher keeps the TUN up, admin rights come from a scheduler task installed once.

Files: `apps_model.py` (root, pure, no tkinter - the data model; read by the host and the mod, written by the mod
only), `vless2socks/app_tun.py` (TUN, task), `mods/apps/` (manifest, `main.py`, modules prefixed `apps_`:
`apps_watcher.py`, `apps_host.py`, `apps_picker.py`, `apps_texts.py`).

## Manifest
`{"id": "apps", "api": 2, "icon": "📦", "name": {"ru": "Приложения", "en": "Applications"}, "entry": "main.py",
"control_port": 10197, "service": true, "backup_files": [], "ipc_commands": []}`. Port env `V2S_MOD_PORT_APPS`.
`service: true` - the host starts it with `--background` (tray only) so the Watcher works without the window.

## Data: settings.json "apps" (apps_model.SETTINGS_KEY)
```json
{"version": 1, "watcher": false, "counters": {"discord": 2},
 "instances": [
   {"id": "app-1a2b3c", "name": "Приложение1", "auto": true,
    "apps": [
      {"sys": "discord1", "exe": "Discord.exe", "name": "Discord",
       "subs": [{"proto": "vless", "proxies": ["Proxy-3", "Proxy-7"]},
                {"proto": "wireguard", "proxies": ["Proxy-12"]}]}]}]}
```
- Lives in settings.json, so every .hbak backup and restore carries it (no `backup_files` needed). After a restore
  the host sends `EVENT backup_restored {}`; the mod reloads.
- `apps_model.normalize` turns any stored value into a valid model and never raises: non-dict parts, apps without
  exe or with a bad service name, unknown proxy types, a repeated type in one app, empty / non-string / repeated
  proxy ids are dropped; a repeated instance id gets a new one; a repeated app service name is dropped WITH its
  proxies (two apps never share a name); `counters` are raised to the largest stored number of every stem.
- `load(get)` / `save(data, set_)` take the settings getter / setter (tests pass fakes); `save` normalizes first and
  stores a deep copy. The mod sends host IPC `REFRESH` after every save (the host redraws the Overview).

## Names (decision of the user 06.11.2026)
- Instance: user name ("Приложение1", default `Приложение<N>` with the first free N), id `app-<8 hex>`; holds several
  .exe; the `auto` flag (default true) is per instance.
- Application = one .exe = one logical proxy group. SERVICE name `<stem><N>` ("discord1"): stem = the .exe name in
  lower case, only `a-z 0-9 _ -`, trailing digits dropped ("My App2.exe" -> "myapp"), nothing left -> "app";
  N = `counters[stem]` (or the largest N in use) + 1. Given once, never changed, NEVER reused: deleting discord2 and
  adding Discord.exe again gives discord3. USER name: free text (default the .exe stem, "Discord"), max 40 chars.
  An empty program name is an error (`ValueError`).
- Subgroup = the proxy type inside an app: service name `<app sys>.<proto>` ("discord1.vless"), shown as
  "Discord · VLESS". Its proxies are proxy service names (cfg "sid", `Proxy-<n>`, service_names.py), in the user's
  order. Types (`apps_model.PROTOS`): vless, wireguard, amneziawg, socks5, openvpn; the type of a proxy is
  `proto_of_url(cfg url)` by URL scheme.
- Links are kept by service names only; every screen shows user names only ("Приложение1 › Discord · VLESS").

## Fallback order (decision of the user 06.11.2026)
The window changes the order of the subgroups with ↑↓ or by dragging ≡ (`apps_console.grip_release`, the same
`apps_picker.dropped` as the proxies in the picker); it is stored in "apps" and is the fallback order.
`apps_model.rules(data, nodes)` -> one `GroupRule(group=app sys, apps=[exe], ports, sids, label)` per app of an
instance with `auto` (all instances with `only_auto=False`): its proxies in the order subgroups -> proxies, only
those the host knows (NODE_LIST sid with a port); an app with none is skipped. One .exe in two apps: mihomo takes
the first PROCESS-NAME rule, so only the first app with live proxies gets a rule (`duplicate_exes` lists the clash
for the window). `app_tun.AppRule(apps, ports=[...], group=...)`: one port - the old rule straight to
`socks-<port>`, no proxy group; several ports - a mihomo `proxy-groups` entry
`{"name": "app-<group>", "type": "fallback", "proxies": ["socks-<p1>", ...], "url": FALLBACK_URL (generate_204),
"interval": 30, "lazy": false}` and the rules point to `app-<group>`: the first live proxy carries the traffic, a
dead one hands it to the next. `signature(rules)` = [group, exes (lower), ports] - the TUN is restarted only when
it changed (user names do not count). Traffic report: `traffic_report(port, name="app-discord1")` counts log lines
`... using app-discord1[socks-1309]`.

## Watcher (mods/apps/apps_watcher.py)
- A toggle button in the mod window (pressed / released) = `data["watcher"]`, stored in "apps". Released: the TUN
  this mod brought up is stopped, nothing else. Pressed: the TUN is kept up for the instances with `auto`.
- `Watcher.step()` (every 10 s in its own thread and at once on `wake()`): load "apps" -> watcher off: stop own
  TUN, done -> host NODE_LIST (no answer: change nothing) -> start the stopped proxies of `needed_sids` through
  `NODE_START` (once per 60 s per proxy) -> `rules`; none: stop own TUN -> TUN not running / starting or the
  signature changed: `self.tun.start(...)`, then wait for it in the background; a failure backs off 30, 60, 120,
  300 s. The window shows `snapshot()`.
- `Watcher.step` holds the ONLY TUN start of the whole program, after the check of `data["watcher"]`;
  `tests/test_isolation.py::test_app_tun_only_on_user_action` enforces it (gui.py, main.py, vless2socks/, mods/).
- TUN manager: `AppTunManager(use_task=True)` when `task_state()` is in `app_tun.TASK_USABLE` ("ok", "mihomo_old"),
  else the UAC way (`AppTunManager()`, a UAC prompt at every start; the window warns about it).
- `Watcher.pause()` / `resume()`: the setup of the task replaces (or removes) `mihomo.exe`, a running TUN holds it.
  `pause()` (a background thread; it waits up to 50 s and does not hold the lock of `snapshot()`): every `step()` does
  nothing and returns "paused" (no start, no NODE_START); a start in progress finishes first (the helper deletes an
  old `stop` file when it comes up), then the TUN of this mod is stopped and awaited. It returns True when the TUN is
  down; False (still up, or up and not this mod's): the window does not run the setup - no UAC for what cannot work.
  The window then always, also after an error or a refused UAC: `set_tun(make_tun(...))` while still paused (a step
  between them would start the old manager), `resume()` in `finally`. `set_tun(None)` is not allowed: `step` needs a
  manager.

## Scheduler task (decision of the user 06.11.2026)
- The Watcher brings the TUN up by itself (at night, after sleep), so a UAC prompt per start does not fit. Once,
  with UAC, `app_tun.install_task()` runs `SETUP_PS1`: it creates `%ProgramData%\vless2socks\app-tun` with ACL
  "Administrators and SYSTEM full, Users read/execute" (`icacls /inheritance:r`), copies `task.ps1`, `helper.ps1`,
  `mihomo.exe` there and registers the task `\vless2socks\AppTun` (current user, Interactive, RunLevel Highest,
  no time limit, IgnoreNew). `uninstall_task()` (UAC once) removes the task and the folder.
  `mihomo.exe` is copied FIRST: a busy file (a running TUN) stops the setup before the scripts change, so they stay
  with the old exe; result.txt then says so ("не удалось заменить mihomo.exe - похоже, TUN ещё работает...").
- `task_state()`: "missing" (no files or no task, `schtasks /Query`), "outdated" (task.ps1 / helper.ps1 there differ
  from the program's text - a real incompatibility: the task is not used, reinstall from the mod), "mihomo_old" (the
  scripts match, mihomo.exe there differs from the program's: the old copy keeps working, the TUN goes up through the
  task without UAC; the window shows a hint and the highlighted "Переустановить", the Watcher toggle does not ask),
  "ok".
- Start: `AppTunManager(use_task=True)` writes `config.yaml` and `request.json` (`{"pid", "egress"}`) to
  `%LOCALAPPDATA%\vless2socks\app-tun` (request_dir), deletes an old `stop`, runs `schtasks /Run /TN
  \vless2socks\AppTun`. Status and mihomo log are written by the task to the protected folder (readable by all);
  stop = file `stop` in the request dir. State not in `TASK_USABLE` ("missing" / "outdated") -> `AppTunError`, nothing
  written.
- Why this is not a UAC bypass: everything that runs elevated (the scripts, mihomo.exe) is in the folder only
  administrators can write; from the user the task takes DATA only - the PID (an integer, checked; the helper only
  watches it) and the egress name (no wildcards, must be an existing adapter, else empty) and the mihomo config.
  Known limit: the config is user-controlled data run by an elevated mihomo; it must stay a TUN config built by
  `build_tun_config` (planned hardening: task.ps1 accepts only the keys build_tun_config writes and socks5
  proxies on 127.0.0.1, mihomo keeps file access inside its work dir).

## Mod control protocol (port 10197)
PING, SHOW, VERSION, QUIT, REFRESH, `EVENT <name> <json>` (backup_restored) as in stages 1-4, plus
`FOCUS <app_sys>` -> `OK`: show the window and scroll to / highlight that application (the host sends it after
`open_mod` from the proxy-card menu).

## NODE (host NODE_LIST) additions
`"proto"` (`apps_model.proto_of_url(cfg url)`, "" when unknown), `"groups"` (ids of the proxy groups the node is in),
`"workspaces"` (ids of the WorkSpaces it belongs to, workspaces.py). The mod's proxy picker filters by them.

## Host: Overview
- System category `sys:apps` ("📦 Приложения", `proxy_groups.APPS_CATEGORY_ID`, no flag - `check` is empty): its
  members are the proxies in any subgroup (`apps_model.member_sids`, cached while settings.json is unchanged).
- Proxy-card context menu: submenu "Приложения ›" - one line per `apps_model.memberships(data)[sid]` entry
  (`Membership.title`, "Приложение1 › Discord · VLESS", with the place in the fallback order); a click opens the mod
  and sends `FOCUS <app_sys>`.
- The old proxy-tab field "TUN для приложений" and its Overview submenu are removed from gui.py.

## Migration of appTun
`apps_model.migrate_legacy(data, cfgs)`: every proxy cfg with a non-empty `appTun` ("Discord, telegram") AND a sid
-> a new instance "TUN: <proxy name>" (sid when the name is empty; cut to 40 chars), every program an app (normal
numbering) with one subgroup of the proxy's type (`proto_of_url`, unknown -> vless) holding that proxy. A proxy
without sid is skipped. Returns every cfg that HAD the key (also empty / skipped ones); the caller drops `appTun`
from them, saves instances.json and "apps". Runs once (after it no cfg has the key).

## Decisions of the user 06.11.2026
1. Several proxies of an application = fallback in order (subgroups -> proxies), not load balancing.
2. The old per-proxy TUN moves into the mod; the field and the Overview submenu go away, their lists are migrated.
3. Admin rights through a scheduler task installed once with UAC; no UAC per start.
4. An instance holds several .exe; each .exe has its own group (service name `<stem><N>`, user name shown).

---

# Mod chains (Chains) - proxy chains (08.11.2026)

Purpose: build a CHAIN of proxies - traffic goes `PC -> hop 1 -> hop 2 -> ... -> hop N -> Internet`; the exit IP is
the one of hop N. Main case (decision of the user 08.11.2026): hop 1 is a VLESS proxy (or a VLESS group of an
application, e.g. `discord1.vless`) used as a bridge, the next hop is a proxy the provider blocks when reached
directly (WireGuard, a foreign SOCKS5, another VLESS). A chain has its own local SOCKS5 + HTTP port, so anything
that can use a proxy can use a chain, and the mod "Приложения" can put a chain into an application's fallback order.

Files: `chains_model.py` (root, pure, no tkinter - the data model; read by the host and both mods, written by the
mods), `chain_strip.py` (root, tkinter - the chain picture widget shared by the mods `chains` and `apps`),
`vless2socks/chain_runtime.py` (pure + subprocess: xray config of a chain, the chain process, probes),
`mods/chains/` (manifest, `main.py`, modules prefixed `chains_`: `chains_console.py`, `chains_watcher.py`,
`chains_host.py`, `chains_texts.py`).

## Manifest
`{"id": "chains", "api": 2, "icon": "⛓", "name": {"ru": "Цепочки", "en": "Chains"}, "entry": "main.py",
"control_port": 10196, "service": true, "backup_files": [], "ipc_commands": []}`. Port env `V2S_MOD_PORT_CHAINS`.
`service: true` - started with `--background` (tray only): the chains with `auto` and the chains used by
applications are kept up without the window.

## Data: settings.json "chains" (chains_model.SETTINGS_KEY)
```json
{"version": 1, "counter": 3,
 "chains": [
   {"id": "chain-3", "name": "discord.wireguard", "auto": true, "port": 1903, "owner": "discord1",
    "hops": [{"kind": "group", "ref": "discord1.vless"},
             {"kind": "proxy", "ref": "Proxy-240"}]}]}
```
- `id` - SERVICE id `chain-<N>`, N = `counter` + 1; given once, never changed, NEVER reused (deleting chain-3 and
  creating a chain gives chain-4). All links (apps subgroups, FOCUS, runtime folders, state) use the id only. The
  window shows it only in the tooltip of the chain name ("Служебный id: chain-3") and in "Служебные имена…".
- `name` - USER name, free text, max 40 chars, edited by a double click on the name (same as the apps mod).
  Default (auto naming, `chains_model.auto_name(data, hops, nodes, app_name="")`):
  created from an application - `<app user name>.<proto of the last hop>` in lower case, spaces -> `-`
  ("Discord" + WireGuard -> `discord.wireguard`); created in the mod - `<name of hop 1>.<proto of the last hop>`;
  no hops yet - `Цепочка<N>` (first free N). A taken name gets ` 2`, ` 3`... Names are not keys: two chains may be
  renamed to the same text, links never break.
- `port` - the chain's local port (SOCKS5 + HTTP on the same port, xray `mixed`-like pair: socks on `port`,
  http on `port + 10000`, as the nodes: 1310 -> 11310), from `CHAIN_PORTS = range(1900, 2000)`: the first one not used by another chain, not a
  node port (NODE_LIST) and free right now. Given once, kept while the chain exists (apps rules, Chrome launchers and
  user configs can rely on it).
- `owner` - the service name of the application the chain was made for (`discord1`), "" for a chain made in the mod.
  Informational only (the window shows "для: Приложение1 › Discord"); the real link is the apps subgroup.
- `auto` - keep it up (the mod Watcher). A chain used by an application with `auto` is kept up anyway.
- `hops` - in traffic order, 1..8 entries:
  - `{"kind": "proxy", "ref": "<sid>"}` - one proxy of vless2socks by its service name (`Proxy-<n>`).
  - `{"kind": "group", "ref": "<app sys>.<proto>"}` - an apps subgroup (`discord1.vless`): its proxies in their
    fallback order. ONLY as hop 1.
  Hop 1 (any proto, also openvpn / amneziawg, or a group) is used through the LOCAL port of the running node(s):
  the chain does not open its own connection to that server. Hops 2..N are built from the proxy URL (host IPC
  `NODE_CONF`) and dialled THROUGH the previous hop (xray `sockopt.dialerProxy`); allowed protos there:
  `CHAIN_PROTOS = ("vless", "wireguard", "socks5")`. amneziawg / openvpn after hop 1 - not supported (they run in
  their own mihomo / OpenVPN process), the window refuses them with that reason.
- `chains_model.normalize` never raises: bad parts are dropped, a group hop after hop 1 is dropped, a repeated id
  gets a new one, a repeated port is cleared (allocated again at start), `counter` is raised to the largest N.
- Runtime state (NOT in settings, not in backups): `runtime/mods/chains/state.json`
  `{"chain-3": {"ok": true, "ping_ms": 412, "ip": "185.184.195.70", "country": "Netherlands", "flag": "🇳🇱",
  "at": "2026-11-08T01:31:22", "hops": [true, true], "via": 1262, "error": ""}}` - the last check (the user asked to
  keep the last ping); `chains_model.load_state()` / `save_state()`.

## Names shared between the mods (decision of the user 08.11.2026)
The user name of a chain lives in ONE place - `settings.json "chains"`. The mod `apps` shows the chain subgroup as
`Discord · ⛓ discord.wireguard` reading the name from `chains_model`; a rename in either mod writes "chains" and
then `chains_model.notify(source)`: host IPC `REFRESH` + `REFRESH` to the control port of the OTHER mod
(`mod_host.find(...)`, `send_control`, skipped when it is not running). Both mods reload "chains" on `REFRESH` and
on `EVENT backup_restored`.

## Runtime (vless2socks/chain_runtime.py)
- One xray process per running chain (`bin/xray.exe`), config `runtime/mods/chains/<id>/config.json`, pid in
  `runtime/mods/chains/<id>/pid`. At mod start every pid file whose process is xray with that config is killed
  (no orphans - the node runner leaves hundreds of xray behind; chains must not).
- `build_chain_config(chain, hop1_port, confs, probe_ports) -> dict`:
  - outbound `hop1` = socks to `127.0.0.1:<hop1_port>` (the node's local SOCKS5, UDP on);
  - outbound `hop<k>` (k >= 2) = `config_builder._vless_outbound / _wireguard_outbound / _socks_outbound` of the
    parsed URL, tag `hop<k>`, `streamSettings.sockopt.dialerProxy = "hop<k-1>"`; no `sendThrough`;
  - inbound `chain-in` socks (UDP on) on `port`, `chain-http` http on `port + 10000` -> routed to `hop<N>`;
  - probe inbounds `probe-<k>` (socks, 127.0.0.1, free ephemeral ports chosen at start, not stored) -> `hop<k>`:
    a probe through `probe-k` tests the chain up to hop k, that is how every hop gets its own globe.
- Hop 1 fallback: candidates = the proxy of hop 1, or the proxies of the group in their order, that the host knows
  and that run (NODE_LIST `running`). The Watcher probes them through their local ports (`generate_204`) and takes
  the first live one (`via`). When it dies the next live one is taken and the chain is restarted with the new port.
- `probe(port, timeout=8) -> (ok, ping_ms)` - GET `http://www.gstatic.com/generate_204` through SOCKS5;
  `exit_ip(port)` - `geo_ip.fetch_geo_via_socks` (ip, country, flag).

## Watcher (mods/chains/chains_watcher.py)
Every 20 s and at once on `wake()`: load "chains" + "apps" -> the chains to keep up = `auto` ones + those in a
subgroup of an apps application with `auto` while apps `watcher` is on -> host NODE_LIST (no answer: change
nothing) -> stopped hop-1 nodes are started with `NODE_START` (once per 60 s per node) -> pick `via` -> start /
restart the chain when it is not running or `signature` (hops, via, port, URLs hash) changed -> probe hops and the
whole chain, write state.json. A failure backs off 30, 60, 120, 300 s. Chains not to be kept up and started by hand
in the window stay up until stopped by hand or the mod exits.

## Mod control protocol (port 10196)
PING, SHOW, VERSION, QUIT, REFRESH, `EVENT <name> <json>` as in stages 1-4, plus
- `FOCUS <chain id>` -> `OK`: show the window, scroll to / highlight that chain (from the apps mod "Расширенно…").
- `NEW <app sys> <proxy sid>` -> `{"ok": true, "id": "chain-3"}`: create a chain for an application (hop 1 = the
  app's vless group when it has one, else the first running VLESS proxy; hop 2 = the proxy), used by the apps mod
  when the chains mod runs; the apps mod can also create it itself through `chains_model` and send `REFRESH`.
- `START <chain id>` / `STOP <chain id>` -> `OK` / `ERR <reason>`; `STATE` -> JSON of state.json.
- `CHECK <chain id> <index>` -> `{"ok": bool}` (or `{"ok": false, "error": "..."}`: bad usage / "no such chain"):
  the manual check of one globe (`chains_watcher.check_hop`), the reply waits for the probe. `index` -1 - the
  whole chain (its port), 0 - hop 1 through the local port of its node (the current `via` first, then the other
  running candidates), k >= 1 - the probe port `probe-<k+1>` of the running chain. A stopped chain: -1 and k >= 1
  are `false` at once, 0 still probes the node. The result of a running chain is written to state.json. Used by
  the apps mini editor for the globes of hops 2..N (it probes -1 and 0 itself).

## Window (mods/chains/chains_console.py) - how a chain looks
```
⛓ Цепочки                                                         [+ Новая цепочка]   [⟳ Проверить все]
┌──────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ 🌐 discord.wireguard ✎   для: Приложение1 › Discord    :1903    ▶ Старт/■ Стоп   ☑ авто   ⟳   🗑         │
│                                                                                                          │
│   ( + )  ─  ┌ bridge1 ──────────────┐  ──▶  ┌ выход ────────────────┐  ─  ( + )                         │
│             │ 🌐 Discord · VLESS     │       │ 🌐 wg-NL-FREE-257      │                                   │
│             │ VLESS · через :1262    │       │ WireGuard              │                                   │
│             └────────────────────────┘       └────────────────────────┘                                   │
│                                                                                                          │
│   Итог: 🌐 работает · 412 мс · 🇳🇱 185.184.195.70 · проверено 01:31                                       │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```
- One card per chain. Header: the CHAIN globe (green - the whole chain answers `generate_204`, gray - no / not
  checked / stopped), the user name (double click -> rename in place; tooltip "Служебный id: chain-3"), owner,
  local port, start/stop, `◎ Chrome`, `auto`, check now, delete (asks; a chain used by applications says by which
  ones).
- `◎ Chrome` (decision of the user 08.11.2026): the chain's OWN Chrome instance - `chrome_launch.launch_chain(cid)`,
  user-data-dir `%LOCALAPPDATA%\Google\Chrome\Chain<N>` keyed by the service id (not the port), the chain port read
  at launch, IP check + toast, `Chrome_Chain_<N>.bat` / "Chrome Chain <N>.lnk" (`ensure_chain_instance`). A stopped
  chain is started by hand first. Details: SYSTEM_PROFILE_SPEC.md 19.5.
- The strip (`chain_strip.ChainStrip`): hop boxes left to right in traffic order with arrows between; role badge
  above every box: `bridge1`, `bridge2`, ... and `выход` for the last one; inside - the hop globe (green / gray: the
  probe through `probe-k`), the name (group: `Discord · VLESS`; proxy: its user name), the proto and for hop 1
  `через :<via>`. `( + )` on the LEFT inserts a new hop 1 (the old hop 1 must then be a proxy of `CHAIN_PROTOS`,
  else the plus is disabled with a tooltip saying why), `( + )` on the RIGHT appends a new exit. A box: click ->
  replace (the picker), right click -> menu: replace, move left / right, remove (a chain keeps >= 1 hop).
- The picker of a hop = a list of proxies (search, filter by proto / WorkSpace / group like the apps picker),
  for hop 1 also the apps groups (`Приложение1 › Discord · VLESS`). Protos not allowed at that place are shown
  grayed with the reason.
- Bottom line: the total globe, ping of the last check in ms, exit IP with flag, time of the check; an error of the
  last check in red ("bridge1 не отвечает", "выход: нет handshake").

## Mod apps: a chain inside an application (decision of the user 08.11.2026)
- apps_model: a new subgroup type `("chain", "Цепочка")` in `PROTOS`; `{"proto": "chain", "proxies": ["chain-3"]}`
  holds chain ids (not proxy sids); service name `discord1.chain`, shown `Discord · ⛓ Цепочка`, its items shown by
  the chain user names. `rules()` takes chain ports from `chains_model` (a chain with a port and state `ok`, or any
  chain with a port when the state is unknown) in the same fallback order as the other subgroups.
- Every application row gets the button `⛓ Цепочка`: it opens the MINI editor under the row - the same
  `ChainStrip` in compact mode with the same `( + )`, hop boxes, globes, total globe, ping and exit IP, so the whole
  chain can be built right there. A new chain from an application: hop 1 = the app's `vless` subgroup (when there is
  none - the picker opens for hop 1 first), the user picks the exit (e.g. a WireGuard proxy) -> the chain is
  created (`owner` = app sys, auto name `discord.wireguard`), and added to the app's `chain` subgroup, the subgroup
  placed FIRST in the app's fallback order (the user made the chain to be used; ↑↓ can move it).
- An EXISTING chain (made in the mod chains or for another application) can be taken instead of a new one (request
  of the user 08.11.2026): the mini editor head has `Выбрать ▾` (a draft) / `Другая ▾` (the app has a chain) - a menu
  of all chains of "chains" (`<name> - <hop titles joined by →> · :<port>`, ✓ at the shown one) ->
  `apps_console.use_chain(app, cid)`: the chain subgroup goes FIRST with that chain first (the chains already there
  stay after it); the chain itself is not changed (no owner change - it is the same object, also used by others).
  `+ подгруппа` has the item `⛓ Цепочка…` that opens the mini editor (the chain subgroup itself is made there).
- `Расширенно…` in the mini editor: `mod_host.open_mod(chains)` + `FOCUS <chain id>` - the same chain in the mod
  Цепочки (all settings). The chain is the same object - a change in either mod is seen by the other (REFRESH).
- The apps Watcher does not run chains: it only puts their ports into the rules; the chains mod keeps them up.

## Host
- IPC `NODE_CONF <sid>` -> `{"ok": true, "sid", "name", "proto", "url"}` / "no such node": the proxy URL for a hop
  2..N (the chains mod needs it to dial that server through the previous hop). Added to `HOST_IPC_COMMANDS`
  and the IPC whitelist; it is QUIET (the URL holds secrets - never logged).
- `vless2socks.spec`: MOD_IMPORTS += chains mod modules, `chains_model`, `chain_strip`, `vless2socks.chain_runtime`.
- `MODS_CONTRACT "Host libraries mods may import"` += `chains_model`, `chain_strip`, `apps_model`,
  `vless2socks.chain_runtime`, `vless2socks.url`, `vless2socks.xray.*`, `geo_ip`, `globe_check`.
- Not now (later, on request): an Overview category "⛓ Цепочки"; a chain as a hop of another chain.

## On-Bridge for WireGuard nodes (fix 08.11.2026)
`vless2socks/xray/config_builder.py`: `bridge_via` was applied only to `VlessServer` / `SocksServer`, so a WireGuard
node with On-Bridge went DIRECT from the physical adapter (the card still showed the bridge) and, where the
provider blocks WireGuard, never got a handshake. Now `WireGuardServer` (not `AmneziaWGServer` - it dials from
its own mihomo) gets `sockopt.dialerProxy = bridge-hop` too; checked by hand 08.11.2026: wg-NL-FREE-257/48/30 work
through the bridge :1262 and get no handshake directly.

## Decisions of the user 08.11.2026
1. Chains are a separate mod "Цепочки"; the mod "Приложения" builds a chain for an application in a mini editor and
   hands over to the chains mod for the full settings (by the chain service id).
2. A chain has an unchangeable service id (tooltip) and a user name (auto name, double click to rename); the user
   name is shared between the mods.
3. Picture: hops left to right, `( + )` on both sides, hop 1 is `bridge1` (by default the app's VLESS group), a
   globe per hop, a total globe, the last ping and the exit IP.

## Implementation notes 08.11.2026 (what the code does where the text above was open)
- Port: the chains mod Watcher allocates it at the first start (`chains_model.allocate_port`); a chain made from
  the apps mini editor gets it at creation (the app rule needs it at once). Until then the card shows `:-`.
- "■ Стоп" in the window keeps a chain stopped even with `auto` until "▶ Старт" or a restart of the mod; on exit the
  mod stops all its xray. state.json also holds `running` and `port`; stopped -> gray globes, last ping / IP kept.
- Hops are probed one by one only when the whole chain does not answer (the error names the broken hop); the exit IP
  is asked after a start and every 10 min.
- `chain_runtime.ChainProcess.stop()` deletes config.json (it holds keys); `xray.log` (warning only, no access log)
  stays. `kill_orphans` kills a pid only when it is a live xray.exe started not later than its pid file.
- `hop_problem(hops, index, hop)`: index = the place the hop takes; the hop now there counts as replaced; a hop that is
  already in the chain is refused ("это звено уже есть в цепочке"), an unknown sid too when NODE_LIST is known.
- apps: `rules(..., chains=None, chain_state=None)`; the apps Watcher does not pass `chain_state` (a dead chain port is
  skipped by the mihomo fallback anyway, and the TUN is not restarted on every check). `GroupRule.chains` lists the
  chain ids. A `chain` subgroup is created only from the mini editor (not from "+ подгруппа").
- Flags: Tk on Windows draws a flag emoji as letters ("NL") - a font limit.
- No full redraw on node state (fix 08.11.2026, live: the exit box blinked / looked collapsed): the apps window
  redraws everything only when the set of proxies, their names, ports or protos change (`apps_console.nodes_shape`);
  running / transitioning (NODE_RESTART of a chain exit node) / chain_bridge update the globes and the chain mini
  editors in place (`nodes_key` -> `update_proxy_globes`, `update_chain_views`). The mod chains does the same.
- The collapsing exit box (fix 08.11.2026, live: hovering the WireGuard exit box squeezed it to its border; it came
  back only when the box before it was hovered): the hop box was a `tk.Frame(width=...)`, and a Tk frame with a
  width / height option re-requests exactly that size (width x 0) on EVERY `configure` - the hover border colour
  and `_fill_cell` configure it. Now the box has no width option; its minimum width is a 0-high strut frame inside
  it that is never configured. Also `<Configure>` of the row only schedules `_relayout` (after idle, one at a time):
  no `update_idletasks` inside Tk's geometry pass.

## Exit node: a busy WireGuard exit rides the chain on its own socket (decision of the user 08.11.2026)
What matters for a WireGuard exit is that the exit IP does not change. A WireGuard key keeps ONE session (see
`wg_conflicts`), so a chain must not dial a WireGuard server whose node runs. Instead the NODE becomes the exit:
- When the exit hop (the last one, N >= 2) is a `wireguard` proxy that is busy - its node runs, or an application
  subgroup holds it, or it already rides this chain - the chain gets `"exit_node": true` (decided when the chain is
  edited and by the Watcher: `chains_model.decide_exit_mode(chain, nodes, apps_data) -> bool`; another exit /
  proto -> false). A free WireGuard exit stays dialled by the chain itself (`exit_node: false`).
- Exit-node mode: the chain gets a stable BRIDGE port `bridge_port` from `BRIDGE_PORTS = range(2000, 2100)`
  (`chains_model.allocate_bridge_port`). The chain xray (`build_chain_config(..., exit_port=<node port>,
  bridge_port=<bridge port>)`) has: hops 1..N-1 as before; outbound `hop<N>` = socks to `127.0.0.1:<node port>`
  (no dialerProxy); inbound `bridge-in` (socks, UDP on, 127.0.0.1:bridge_port) routed to `hop<N-1>`; `chain-in`
  and `probe-N` -> `hop<N>`. The node itself is put On-Bridge THROUGH the chain: host IPC
  `NODE_CHAIN_BRIDGE <sid> <chain id> <bridge port>` stores `cfg["chain_bridge"] = {"chain", "port"}` in
  instances.json and restarts the node when it runs; its xray then dials the WireGuard server with
  `dialerProxy = bridge-hop` -> `127.0.0.1:<bridge port>` (the same code path as On-Bridge, `bridgeVia`). The node
  keeps its own socket (`:1310` / `:11310`), its key and server: the exit IP stays the same.
  `NODE_CHAIN_BRIDGE <sid> - 0` clears it. The Watcher sets it when it differs from NODE_LIST, starts a stopped
  node (NODE_START), and clears it when the chain is deleted, stopped by hand, or its exit changes / leaves exit-
  node mode. The mod exiting does NOT clear it (the service comes back; the node waits for the bridge port).
- Host: a node with `chain_bridge` ignores the normal On-Bridge choice (bridge nodes, quick pick, rotation): its
  `bridgeVia` is always `127.0.0.1:<port>` (strict, no fall back to direct - direct is what the provider blocks).
  NODE_LIST gets `"chain_bridge": {"chain", "port", "name"}` or null. The proxy card (Overview and the proxy tab)
  shows the On-Bridge badge as `⛓ On-Bridge · <chain name>` (name from chains_model); a click opens the mod
  chains and sends `FOCUS <chain id>` (like open_apps_mod).
- Nesting (chain in a chain): a node that rides a chain (chain_bridge of chain A) may be hop 1 (bridge1) of another
  chain B - B then goes through A inside that node. It may NOT be hop 2..N of another chain (it cannot be re-bridged;
  `hop_problem`: "узел уже едет по цепочке <A>: только bridge1 (вложенная цепочка)"). In the strip the hop box of
  such a node shows a MINI line `⛓ <A name>: <hop titles of A joined by " → ">`; a click focuses chain A
  (`ChainStrip(on_nested_click=cid)`; in the apps mini editor - opens the mod chains with FOCUS). The exit box of A
  itself shows the note `свой сокет :<node port> · On-Bridge`.
- wg_conflicts: in exit-node mode the running node of the exit is NOT a conflict (it is the exit).

## Hop auto-pick (decision of the user 08.11.2026)
A proxy hop may be picked automatically: when it FAILS, the Watcher takes the working proxy of the hop's pool with
the LOWEST ping. Only on a failure - a working hop is never switched.
- Data: the hop gets `"auto": true, "pool": ["Proxy-1", "Proxy-2", ...]` (only when set; a plain hop stays
  `{"kind", "ref"}`); `ref` is the proxy in use now - the Watcher writes the pick there (settings.json, so both mods
  and the auto name follow). `chains_model.hop_auto`, `set_hop_auto(chain, index, on, pool)` (the current proxy is
  always in the pool), `pool_candidates(chain, index, sids, nodes, apps)` -> the reason a proxy cannot take the
  place: a proto not allowed there, a node that rides another chain, a WireGuard key held by a running node or an
  application (probing it through the chain would knock the node out), unknown proxy. A group hop has its own
  fallback order - no auto-pick; the node hop (node mode) is never auto-picked.
- Hop 1: when the current proxy's local port does not answer, the running pool proxies are probed through their
  local ports; the lowest ping becomes hop 1.
- Hops 2..N: the chain xray carries every usable candidate as an extra outbound `hop<k>c<j>` dialled through the hop
  before it, with a probe inbound `cand-<k>-<j>` (`build_chain_config(candidates=...)`, candidate URLs from
  NODE_CONF, part of the signature). When the check names that hop as broken, the candidates are probed; the live
  one with the lowest ping becomes the hop, the chain restarts at once (no back-off). None answers - the error says
  "автоподбор: ни один прокси пула не отвечает" and the usual back-off applies.
- Window: the hop menu (right click) "🔄 Автоподбор…" -> modal `chains_picker.PoolPicker`: the flag "Автоподбор при
  падении: ..." and the pool - the same search and filters as the hop picker, click toggles a proxy, grayed ones
  with the reason; the hop box says `🔄 авто из N`. The apps mini editor shows the note but has no pool dialog
  (it is edited in the mod chains).

## Node hop: a busy WireGuard hop in the MIDDLE rides the chain too (decision of the user 08.11.2026, variant 2)
Live case: `ARGENTINA 1 (VLESS) -> wg-NL-FREE-30 (node :1312 runs) -> SystemProxy_PaidGermany (SOCKS5)` - the
WireGuard hop is bridge2, not the exit, and the chain dialled the same key as the running node. Exit-node mode is
generalized to any hop 2..N:
- `node_hop` (chain field, int): the index 1..N-1 of the FIRST hop that is a busy WireGuard proxy
  (`chains_model.decide_node_hop`: its node runs, an application subgroup holds it, or it rides this chain);
  0 - none. `exit_node` stays = bool(node_hop) (old readers); `normalize` turns an old `exit_node: true` into
  `node_hop = N-1`. One node hop per chain (one bridge port): a second busy WireGuard hop stays a conflict.
  `chains_model.node_index(chain)`, `node_port(chain, nodes)` (`exit_port` - its old name).
- Runtime `build_chain_config(..., exit_port=<node port>, bridge_port=<bridge>, node_hop=<i>)`: hops before the node
  as usual; outbound `hop<i+1>` = socks to the node's own socket (no dialerProxy); `bridge-in` -> `hop<i>` (the node
  dials its WireGuard server through it, `chain_bridge` as before); the hops AFTER the node are dialled through it
  (`dialerProxy = hop<i+1>`). `urls` = the URLs of the other hops 2..N (N-2 of them). `node_hop=None` - the exit.
  The signature includes it.
- Watcher: NODE_CONF is not asked for the node hop; NODE_CHAIN_BRIDGE / NODE_START / NODE_RESTART go to the node
  of `node_hop`; `_sync_bridges` keeps the bridge while that node is still the chain's node hop.
- Window: the node hop box says `свой сокет :<node port> · On-Bridge` wherever it stands; no conflict text on it.
- Limit: the hops after the node go through the node's SOCKS5 - TCP always; UDP to a SOCKS5 exit behind it may not
  pass (the node's SOCKS UDP ASSOCIATE through xray). TCP traffic (browsers, Discord text) is not affected; UDP
  (voice, QUIC) through such a chain has to be checked live.

### AmneziaWG as a hop 2..N (decision of the user 08.11.2026)
AmneziaWG runs in its own process (mihomo): the chain's xray cannot dial it. It may still stand anywhere in a chain -
as the NODE hop: `chains_model.NODE_HOP_PROTOS = ("amneziawg",)`.
- `decide_node_hop`: an AmneziaWG proxy hop 2..N is the node hop ALWAYS (running or not), before any busy WireGuard
  hop. `hop_problem`: AmneziaWG on hops 2..N is allowed while no other hop 2..N is AmneziaWG (one bridge port); a
  second one - only hop 1 ("уже есть звено-узел"). `can_add(left)` the same. `pool_candidates` never offers it for
  auto-pick on hops 2..N (no second process for a probe). OpenVPN stays hop 1 only.
- Runtime: unchanged (node mode is protocol independent). The node gets `chain_bridge` -> GUI `bridgeVia` ->
  `main.py` `AmneziaWGTunnel(server, via=bridge_via)` -> `amneziawg.build_mihomo_config(..., via=)`: a SOCKS5 proxy
  `bridge-hop` (UDP on) to the bridge port and `dialer-proxy: bridge-hop` on the WireGuard proxy - mihomo reaches
  its AmneziaWG server through the hops before it. The same `bridgeVia` works for the classic On-Bridge flag.
- On-Bridge via chains: `make_onbridge_chain` accepts AmneziaWG nodes; `onbridge_migrate` moves them too.

## Manual check by a click on a globe (decision of the user 08.11.2026)
Every globe in vless2socks - the host (Overview cards, mod cards, the proxy tab) and the mods (chains, apps) - is a
button: a click checks NOW. While the check runs a wheel (an arc) turns around the globe; then the globe is green
when it passed, or red for 2 s (`globe_check.FAIL_MS`) and then gray again. One check per globe at a time - a second click while it
runs is ignored.
- `globe_check.py` (root, pure Tk + threading, no gui / mods import; colors are passed in):
  `run_check(anchor, check, show, key=None, done=None, fail_ms=FAIL_MS, thread=None) -> bool` - `check()` runs in a
  thread (never on the Tk thread; an exception = failure), `show(state)` on the Tk thread: "checking", then "ok" /
  "fail", and "idle" after `fail_ms` when it failed; False - a check with this key runs already.
  `GlobeCanvas` - a small canvas with the globe and the wheel, a drop-in for `tk.Label(text="🌐")` (`config(fg=)`,
  `cget("fg")`, `show(state, colors, idle)`). `CanvasSpinner` - the wheel on an existing canvas around a globe drawn
  there (the Overview cards). `color_of(state, colors, idle)`.
- Host: a node globe probes `generate_204` through the node's local SOCKS5 (`gui._globe_check_node`, logged as
  `🌐 [проверка] <name> :<port>: ...`); Overview cards - `CardModel.on_globe_click` / `globe_spin`.
- Mod chains: the chain globe and every hop globe -> `chains_watcher.check_hop` (see `CHECK` above), in the window
  through `ChainStrip(on_globe_click=index)`; the strip keeps the wheel on the hop while the view is redrawn in place
  (no blinking of the exit hop).
- Mod apps: proxy globes probe the proxy port; the mini editor - -1 / 0 itself, hops 2..N through `CHECK` of the
  mod chains (the mod chains not running -> failure).
- `vless2socks.spec` MOD_IMPORTS lists `globe_check` (the mods import it; the host imports it in gui.py too).

## On-Bridge via chains (stage 2) (decision of the user 08.11.2026)
In the Overview the chains replace the classic On-Bridge (SYSTEM_PROFILE_SPEC.md 15.6; the classic code stays only
for a roll back).
- One SERVICE chain per On-Bridge node, "On-Bridge · <node name>": chain fields `"service": "on_bridge"`
  (`chains_model.SERVICE_ONBRIDGE`) and `"node": "<sid>"` (absent / "" in a normal chain; `normalize` keeps them),
  `named` true, `auto` true, `owner` "", hops [bridge, node], `node_hop` 1, `exit_node` true. The node rides the
  chain's bridge port through `chain_bridge` (as the exit node above): its own socket, key and exit IP.
- Hop 1: `{"kind": "proxy", "ref": <bridge now>, "auto": true, "pool": [...], "pool_source": "bridge",
  "pool_exclude": [sid, ...], "pref": <sid> | ""}`. `pool_source` "bridge" = a dynamic pool: every node with
  NODE_LIST `"bridge": true` in NODE_LIST order, `pref` first, minus `pool_exclude`, minus the node itself
  (`effective_pool(hop, nodes, own)`); `pool` keeps the last computed one (for show). A new bridge joins every
  service pool, an unflagged one leaves.
- `chains_model`: `is_service(chain)`, `onbridge_chain(data, sid)`, `bridge_sids(nodes)`,
  `effective_pool(hop, nodes, own="")`, `make_onbridge_chain(data, sid, nodes=(), pref="", exclude=())` (the
  existing one when there is one; ref = pref, else the first of the pool; ValueError: no bridges - "нет мостов:
  отметьте прокси флагом 🌉 Bridge", AmneziaWG / OpenVPN - "<proto>: On-Bridge через цепочку пока не
  поддерживается"), `set_onbridge_pool(data, sid, pref="", exclude=())`, `remove_onbridge_chain(data, sid)`.
  `decide_node_hop` of a service chain is always 1; `pool_candidates(chain, 0, ...)` and the hop 1 auto-pick use
  `effective_pool`; hop 2 cannot be changed ("служебная цепочка On-Bridge: меняется из Обзора").
- Watcher: a service chain is a normal node-mode chain (NODE_CHAIN_BRIDGE, NODE_START, NODE_RESTART after the
  chain restarts); hop 1 is auto-picked by the lowest ping from `effective_pool` when it fails and when the current
  bridge left the pool. STRICT: no live bridge - the chain waits ("нет живого моста"), the node stays on the
  chain's bridge port, never direct.
- Window: service chains are shown ("служебная · On-Bridge узла <name>"), may be deleted (asked); the mod apps does
  not offer them in "Выбрать ▾" (`apps_console.chain_choices`).
- Host (gui.py): NODE_LIST `"bridge": bool`; the Overview menu "⛓ On-Bridge через цепочку" (check = the node has
  its service chain; make / remove + save + REFRESH to the mod chains, in the background - never
  `chains_model.notify` from the GUI thread) instead of "↪ On-Bridge", also for selected proxies, the SystemProfile
  card and the proxy tab; "🌉 Настройка bridge…" -> host modal `onbridge_dialog.py` (bridges with checks ->
  `pool_exclude`, preferred -> `pref`, "Расширенно…" -> open the mod chains + `FOCUS <id>`) -> `set_onbridge_pool`;
  card badge "⛓ On-Bridge · <bridge now> :<port>"; "через мост: N" counts nodes with a service chain;
  Check IP + 🌉 through the bridge port of the chain.
- Migration `onbridge_migrate.py` (root, pure, no gui / mods import):
  `plan(cfgs, chains_data, nodes) -> [{"sid", "name", "port", "proto", "pref", "pref_port", "strict", "action":
  "chain" | "skip", "why", "note"}]` - nodes with cfg `"on_bridge": true` and not `"bridge": true`; `bridge_pref`
  (the PORT of a bridge) -> the sid of that bridge (no longer a bridge -> "" and a note); skipped with the reason:
  no sid, a repeated sid, AmneziaWG / OpenVPN, an unknown link, a service chain already there, the node already
  rides another chain (`chain_bridge`), no bridges.
  `migrate(cfgs, chains_data, nodes, dry_run=False)` - `make_onbridge_chain` per "chain" row into `chains_data`;
  a moved cfg gets `"on_bridge": false`, `"on_bridge_migrated": "<YYYY-mm-dd HH:MM:SS>"` (`bridge_pref` /
  `bridge_strict` stay); returns the rows + `"result"`: "done" / "skip" / "error: <reason>" ("dry-run" with
  dry_run, nothing changed), `"chain"` (id), `"bridge"` (hop 1 sid). An error leaves that node classic.
  `backup(instances_path, settings_path, root=None) -> Path` (`backups/onbridge_<YYYYmmdd_HHMMSS>/`, `_2` when the
  second is taken), `rollback(backup_dir, instances_path, settings_path)` (the current files go to
  `backups/onbridge_prerollback_<time>/` first; a broken JSON copy is refused), `nodes_from_cfgs(cfgs)` (NODE_LIST-
  like dicts from instances.json in Overview order: sid, name, port from `listen`, proto from the link, running
  False, bridge). CLI: `--plan` (reads instances.json + settings.json, prints the plan and a trial run on copies; no
  links / keys), `--rollback <dir>` (refused while the GUI holds `.vless2socks.lock`, `--force` overrides).
  The move itself only through the GUI: menu "Перенести On-Bridge на цепочки…" / IPC `ONBRIDGE_MIGRATE
  [--dry-run]` - confirm with the plan, backup, migrate with the LIVE cfgs, the GUI's own save of instances.json,
  `chains_model.save`, REFRESH to the mod chains; nothing is restarted by the host (the Watcher's
  NODE_CHAIN_BRIDGE restarts a running node).
- Tests: `tests/test_onbridge_migrate.py`.

### Integration notes (08.11.2026, what the code does where the text above was open)
- Host IPC: NODE_LIST has `"bridge": true|false` (exactly bool - `bridge_sids` checks `is True`) and
  `"onbridge_chain": "<chain id>" | null`; `on_bridge` of NODE_LIST is true for a node with a service chain too.
  `NODE_SET_ON_BRIDGE <port> 1|0` now switches the SERVICE CHAIN of the node (the profile card of the mod profiles
  uses it; reply `restarting` is always false, plus `chain`), `NODE_BRIDGE_SETUP` opens the new bridge dialog.
  `ONBRIDGE_MIGRATE [--dry-run]` -> one JSON line `{ok, dry_run, plan, backup, done, skip, errors}` (no confirmation
  window over IPC; read it with `send_ipc_request`, `send_ipc_command` reads only 1 KB).
- Switching off with the mod chains not running / not installed: the host clears `chain_bridge` of that node itself
  (else it would wait for the port of a deleted chain forever).
- `make_onbridge_chain`: a `pref` that is not a bridge (with known nodes) is kept as `pref` but hop 1 starts on the
  first bridge of the pool; `set_onbridge_pool`: a non-empty `pref` becomes the current bridge at once, an excluded
  current bridge gives way to the next of the pool; no service chain - KeyError.
- No live bridge: the node is still put on the chain bridge (NODE_CHAIN_BRIDGE) and waits; a STOPPED node is not
  started then. A bridge that left the pool (flag removed / excluded) is replaced at once, without the back-off.
- In the window of the mod chains a service chain is marked "служебная · On-Bridge узла <имя>"; hop 2 cannot be
  changed (the reason in the status line), hop 1: "🔄 Автоподбор…" lists only the bridges (unticked ->
  pool_exclude), a manual replacement makes the chosen bridge `pref`. The mod apps does not offer service chains.
- A bridge that is ALIVE but does not carry the node (the node hop fails while bridge1 answers - e.g. the bridge's
  provider blocks WireGuard; live 08.11.2026: the WG nodes worked through GERMANY 5 and died on 02-Russia after the
  migration) is marked for this chain for `BAD_BRIDGE_S` (600 s) and the live pool bridge with the lowest ping that
  is not marked takes its place, the chain restarts at once (`chains_watcher._rotate_bridge`, as the classic quick
  pick did). All marked - the error says so and the usual back-off applies; the marks expire.

## SystemProfile chains never go through Russian / Belarusian IPs (decision of the user 08.11.2026)
- settings.json `sp_chain_geo_block` (`chains_model.GEO_BLOCK_KEY`), default **true** (`settings_manager.DEFAULT_SETTINGS`).
  Options -> card "⛓ On-Bridge через цепочки" -> "Цепочки SystemProfile: никогда не через российские и белорусские IP":
  switching it OFF asks first (warning, default "No"); every change sends REFRESH to the mod chains.
- A SystemProfile chain (`chains_model.sp_chain`): one of its proxies - any hop, the proxies of a group hop, the node
  of a service chain - is a System_Proxy node (NODE_LIST `system_proxy`). The rule checks every other hop: its node's
  exit country (NODE_LIST `country` / `flag`) must not be Russia / Belarus and must be KNOWN ("не проверена" is
  refused too). The System_Proxy nodes themselves and the node hop are not checked (the rule is about the way).
  `geo_problem`, `geo_blocked_hops`, `blocked_country`; `pool_candidates` and `hop1_candidates` leave such proxies
  out.
- Watcher: a forbidden hop 1 with auto-pick (every service chain) is replaced by an allowed live pool bridge with
  the lowest ping; a forbidden auto hop 2..N - by the first allowed pool proxy; a forbidden hop without auto-pick
  stops the chain ("<role>: IP Russia - запрещено для цепочек SystemProfile"). No allowed bridge: the chain process
  is stopped (never on through a forbidden bridge), a service chain's node waits on the chain bridge.
- A SERVICE chain stopped by hand ("■ Стоп") keeps its node on the chain bridge (`manual_stop`, `_sync_bridges`):
  the node waits, never direct; an ordinary chain stopped by hand lets its exit node go as before.

## Hop service id, hop type, 🔒 lock and proxy sets (decision of the user 09.11.2026)
- Hop service id: `"id": "hop-<N>"` in the hop, N = `hop_counter` + 1 of "chains"; given ON DEMAND - when the hop
  menu (right click) opens for a hop without one (`chains_model.ensure_hop_id`); never changed, never reused. It
  belongs to the PLACE: a replaced proxy keeps it (`replace_hop`), a moved hop takes it along. Shown as the first
  menu entry "Служебный id звена: hop-12" (click - copy) and in the tooltip of the hop name; `find_hop(data, id)`.
  `normalize` drops a repeated id; old data without ids stays as it was (no `hop_counter` key until an id is given).
- Hop type: `"type"` - one of `HOP_TYPES` = the proxy types of vless2socks (vless, wireguard, amneziawg, socks5,
  openvpn). Stored only when set by the user (the menu "Тип звена ▸" or a set); else `hop_type()` = the proto of the
  proxy / group. A stored type follows its proxy (`sync_sets`). Changing the type (`set_hop_type`) takes a proxy of
  the new type: the picker opens with only that type (`HopPicker(only_type=...)`); a type not allowed at that place
  is grayed with the reason (`type_problem`: OpenVPN only bridge1; AmneziaWG on hops 2..N - the node hop). The
  replace picker starts filtered to the hop's type (`type_filter`), any type may still be chosen. The own pool and
  the auto-pick take only proxies of the hop's type (`pool_candidates`: "тип звена VLESS, а прокси - SOCKS5").
- 🔒 lock: `"lock": true` - auto-pick never changes the hop (`hop_auto` is False; no candidates in xray, no repick);
  the pool / set stay for later. Menu "🔒 Закрепить (без автоподбора)" / "🔓 Открепить"; the hop box shows a yellow
  🔒 next to the name - a click unpins. A gray 🔒 (no click, the reason in the tooltip) marks hops where auto-pick
  never works by itself (`lock_reason`): a group hop (its own fallback order), the node hop, the node of a service
  chain.
- Sets: "chains" -> `"sets": [{"id": "set-<N>", "name", "type", "proxies": [sid, ...]}]`, `"set_counter"` (ids never
  reused, only present once a set exists; max `MAX_SETS` = 64). The built-in set of every type `all:<type>`
  ("Все VLESS" - every proxy of that type in NODE_LIST order, dynamic). A proxy hop binds one set of its type
  (`"set": "set-3" | "all:vless"`, `bind_set`): auto-pick on, the pool = the set members of the hop's type with the
  current proxy first (`set_members`), refreshed on every Watcher step / edit (`sync_sets` from `refresh`) - one
  edit of a set changes every hop bound to it. A set of another type is unbound; a deleted set (`remove_set`)
  leaves its hops their last pool. Menu "Набор ▸": "Без набора (свой пул)", the sets of the hop's type with their
  size, "＋ Новый набор <type>…" (modal `chains_picker.SetPicker`: the name and the proxies of that type; the new set
  is bound to the hop at once), "✎ Изменить набор …", "🗑 Удалить набор …" (asks, says how many hops use it). The
  hop box note: `🔄 набор "Быстрые" · 5`.

## The mod apps shows a chain as the mod chains draws it (decision of the user 09.11.2026)
One picture, one source: the view of a chain card is built only by the mod chains (its live Watcher state, its
NODE_LIST) and the mod apps draws that view.
- `chain_strip.view_to_dict(view)` / `view_from_dict(d)` - the JSON form of a `ChainView` (hops with role, title,
  type, ok, note, error, nested, ref, hop_id, lock, lock_why); `view_from_dict` is tolerant (None - not a view).
- Mod chains control port (10196): `VIEWS` -> `{"ok": true, "views": [view dict + "service", "owner", "users",
  "auto"]}` - every chain in data order; `VIEW <chain id>` -> `{"ok": true, "view": {...}}` / `{"ok": false,
  "error": "..."}`. No secrets in a view.
- Mod apps: asks `VIEWS` in its worker thread (with the "chains" re-read); the mini editor of a CREATED chain shows
  the view from the mod chains; the mod chains not running / old / no answer - its own `view_of` as before; right
  after an edit in the mini editor its own view until a newer `VIEWS` comes; changes are applied in place.
- Choosing a built chain ("Выбрать ▾" / "Другая ▾"): a modal list of the built chains (no service chains), each
  shown as its compact strip from that view, owner / users under it, search by name; the choice -> `use_chain`.
- Service chains for applications (decision of the user 09.11.2026): a service On-Bridge chain of a WireGuard
  node may be taken by an application (`chains_model.service_for_apps`) - the app traffic goes to the node's own
  socket, the key keeps one session. ONE application at a time: `app_chain_problem(data, apps, cid, app_sys,
  nodes)` - "занята: <app>" while another application has it in its chain subgroup or another chain rides it
  (`chain_holders`: a hop whose node has NODE chain_bridge to it). The chooser lists such chains marked
  "служебная On-Bridge (WireGuard)", a held one grayed "нельзя: занята: ..." and not selectable; `use_chain`
  checks again on FRESH apps data (another window may hold an old list). Service chains of other node types are not
  offered. A service chain is not edited from the mini editor (`_edit_chain` refuses: changed from the Overview).

## Copies of chains and a hop via the node's own socket (decision of the user 09.11.2026)
Replaces "Service chains for applications" above (one application at a time): an application NEVER uses a service
On-Bridge chain itself - only its COPY, so the place of the node can be auto-picked among WireGuard, AmneziaWG and
other endpoints ("блок на использование оригинала").
- A copy (`chains_model.clone_chain(data, cid, nodes, owner, name="")`) is an ORDINARY chain with `"clone_of": <id
  of the original>`, its own id, port and name (default "<original> · копия", `named`). The copy of a service chain:
  hop 1 - the bridge with the pool computed now (own pool, auto on); the node - a hop `"socket": true`. An ordinary
  chain - the same hops (no hop ids). `clone_of(data, cid, owner)` - the copy made for that owner.
- A hop via the node's own socket (`"socket": true`, hops 2..N of an ordinary chain only, `set_hop_socket`): a
  RUNNING node of it is used through its own local socket (any proto) - the node keeps its own route (direct or its
  own service chain) and its key, nothing races; a stopped node of CHAIN_PROTOS is dialled through the previous
  hop. `pool_candidates` allows any type there (running AmneziaWG / OpenVPN too).
- Mod apps: the chooser ("Выбрать ▾" / "Другая ▾") lists every chain, service ones (any node type) marked
  "служебная On-Bridge · будет создана копия для приложения" ("... у приложения уже есть копия <name>" when the app
  has one). Choosing a service chain -> `use_chain`: the app's existing copy or a new one (owner = the app sys, a
  port, name "<app> · <node>", e.g. "Discord · wg-NL-FREE-257"), made on FRESH "chains" and saved; the COPY goes first in the app's chain subgroup, the original id is
  removed from it. Two applications - two copies.
- Mod apps, old data: a service chain id in a chain subgroup (the version before put it there directly) is
  replaced by the app's copy at the same place - `AppsConsole.migrate_service_chains()` at start, and before every
  re-read of "apps" / "chains"; on fresh data of both keys ("chains" saved first), idempotent; the status line says
  "Служебная цепочка <orig> заменена её копией <copy> в "<app>"".
- The copy is edited in the mini editor as any chain (( + ), replace, rename); a socket hop stays a socket hop when
  its proxy is replaced. The service chain itself is still not edited there.
- Mod chains: "⧉ Копия" on every card (also a service one) -> `clone_chain(owner="")`, "Создана копия <src>:
  <name>". Hop menu: checkbox "🔌 Через свой сокет узла" (hops 2..N of an ordinary chain; disabled for hop 1, a group,
  a service chain); turning it on drops the stored hop type and unbinds a set (a set is of one type; the hop keeps
  its last pool as its own). For a socket hop "Тип звена: разные (через сокет)" and "Набор: свой пул (разные типы
  через сокет)" are shown disabled - the mixed pool is edited in "🔄 Автоподбор…": the list is not limited by a type,
  gray ones and reasons from `pool_candidates`, a hint line about mixed types. The replace picker has no type filter
  first for a socket hop.
- `chain_strip`: a socket hop note "через сокет :<port of the node>" / "через сокет · узел не запущен" ("через
  сокет" without NODE_LIST), plus "🔄 авто из N" when auto; a copy - `ChainView.clone_of` (the original's name while
  it exists in data; in VIEW / VIEWS too): "⧉ копия <name>" after the name (compact: "⧉ копия"), "Копия цепочки <name>" in the name tooltip.

## Storing "chains" never reverts another writer (fix 09.11.2026)
Live bug: a hop replaced and pinned (🔒) in the window came back as the old proxy, the lock gone. The Watcher loads
"chains" once per step and a step lasts minutes (probes, nodes settling, bridge rotation); every store of the step
(auto names, a port, the bridge pool of a service chain, an auto-pick, a bridge port) wrote that whole snapshot back
over the key - every edit made meanwhile was lost, in every chain.
- `chains_model.merge3(base, mine, theirs, prefer)` - three-way merge: only what the writer changed since `base`
  goes over what is stored now; dicts by key, chains by id, hops (same count) by index; a field both changed -
  `prefer` wins. `save_merged(base, mine, prefer)`.
- Watcher: every store is `_save_data` - merged over a FRESH load (prefer the stored, i.e. the user's value), the
  step's data becomes the merged result. The auto-pick (`_set_hop_ref`) re-reads the hop and leaves it alone when
  it was pinned or changed since the step loaded it.
- Window of the mod chains: `commit` stores merged with the last loaded / stored data as the base (prefer its own
  edit), so what the Watcher stored in between stays.

## Fastest favorites with reserved exits (decision of the user 09.11.2026)
Goal of the user: `discord.exe -> the working VLESS with the lowest ping of my Discord favorites -> the working
WireGuard / AmneziaWG with the lowest ping of my Discord favorites -> internet`. His design: "duplicate the proxy
interface on a virtual port and block the original" for WireGuard / AmneziaWG (one key = one session: a key used by
two processes knocks itself out).
- Favorites = the user's SETS (chains "sets"; clarified by the user 09.11.2026): logical groups he creates himself,
  as many as he wants, each for hops of a given type; choosing a favorites set for a hop of a concrete chain
  defines the RANGE the auto-pick of that hop takes from (only its proxies, of the hop's type). A set may hold
  several types for a mixed hop (`"types": [..]`, e.g. WireGuard + AmneziaWG for a reserved exit; `"type"` stays
  = the first one for old data). No link to application subgroups (not wanted). Built-in "Все <type>" sets stay.
  The windows call them "Избранное" (menu of a hop "Избранное ▸": the sets that fit the hop, "＋ Новое
  избранное <type>…", edit, delete).
- Fastest pick (`"fast": true` on a hop with auto-pick): the Watcher measures every live candidate continuously and
  takes the working one with the lowest ping - not only on failure; it switches to a candidate that is faster by
  more than `FAST_GAIN` (30 % and 100 ms) at most every `FAST_HOLD_S` (300 s); on failure at once.
- Reserved exit (`"reserve": true` on a hop 2..N, its pool of WireGuard / AmneziaWG): every proxy of the pool is
  RESERVED by the chain while the chain is kept up: the host stops its node and refuses to start it (NODE_RESERVE
  <sid> <chain id> | NODE_RESERVE <sid> - 0; NODE_LIST "reserved": {"chain", "name"} | null; the start button, the
  apps Watcher, autostart, SystemProfile skip it with "зарезервирован цепочкой <name>"). The chain runs PRIVATE
  copies: WireGuard - xray wireguard outbounds of the chain (dialled through the hop before, candidates as today);
  AmneziaWG - one private mihomo per candidate (`amneziawg.build_mihomo_config(server, port, via=<chain bridge
  port>)`) on a free local "virtual" port, socks outbound to it; its server is reached through the hops before (the
  bridge port -> hop k-1). All candidates are probed in parallel through the chain; the pick follows "fast".
- Not reservable (grayed with the reason): System_Proxy / Work_Proxy / Telegram proxies, a node with its own
  On-Bridge (service chain), a proxy in an ordinary (non-chain) subgroup of an application, a proxy reserved by
  another chain. A running node that would be stopped is listed and asked before.
- Released when the hop / chain is changed, stopped by hand, deleted: NODE_RESERVE <sid> - 0, the node may start
  again (it is not started by itself).
- Host (gui.py, done 09.11.2026): `NODE_RESERVE <sid> <chain id> [<chain name - the rest of the line>]` stores
  `cfg["chain_reserve"] = {"chain", "name"}` in instances.json (kept over a restart of the GUI) and stops a running
  node (a node starting at that moment is stopped once it is up); `NODE_RESERVE <sid> - 0` (or `- -`) releases it.
  Reply: `{"ok": true, "sid", "stopped": bool}` | `{"ok": false, "error": "<reason in Russian>"}`; refused for
  System_Proxy / Work_Proxy / Telegram proxy, a node with its own On-Bridge (service chain), a link other than
  WireGuard / AmneziaWG, a node another chain reserved ("уже зарезервирован цепочкой <name>"). The check "in an
  ordinary subgroup of an application" is the mod's. NODE_START / NODE_RESTART of a reserved node ->
  `{"ok": false, "error": "зарезервирован цепочкой <name>"}`; NODE_STOP stays allowed. Every start path of the GUI
  refuses it (start / start_async / restart / reconnect / Start all / a group / autostart / the Watcher / power
  recovery; the Start button and the card menu say why in a dialog, the rest in the log and the status line); an
  orphan process on its port is freed. The Overview card shows the badge `🔒 резерв цепочки <name>` (a click opens
  the mod chains with FOCUS <chain id>). The apps Watcher neither starts a reserved proxy nor puts its port into
  the rules (`apps_watcher.usable_nodes`).

## Windows of favorites, fastest and reserve (mod chains, 09.11.2026)
- Texts: "Набор" is "Избранное" everywhere in the mod chains (en "Favorites"); the hop box note is `⭐ <name> · N`.
- Hop menu "Избранное ▸" (`chains_model.sets_for(data, type_, hop_=h, nodes=nodes)`): "Без избранного (свой пул)",
  the fitting sets with their size (`set_members(..., types=hop_set_types(h))`), "＋ Новое избранное <type>…" (a
  reserved hop: "WireGuard + AmneziaWG", `types=["wireguard", "amneziawg"]`; the new set is bound to the hop at
  once), "✎ Изменить "<name>"…", "🗑 Удалить "<name>"…" (asks, says how many hops use it), "★ Управление
  избранным…". A socket hop keeps its menu disabled ("Избранное: свой пул (разные типы через сокет)").
- "★ Управление избранным…" (hop menu, the header button "★ Избранное"): one non-modal window
  `chains_picker.SetsManager` - every user set with its name, types, number of proxies and of hops bound to it
  (`chains_picker.set_rows(data, nodes)`, `set_users`), ✎ edit / 🗑 delete per row, "＋ Новое избранное ▾" with a menu
  of the types (each hop type and "WireGuard + AmneziaWG"; the set is bound to no hop, `ChainsConsole.create_set`).
  A second call raises the same window; it is redrawn after every action.
- `chains_picker.SetPicker(parent, type_, nodes=, apps_data=, colors=, title=, set_=, types=[..], reserve_check=fn,
  scale=)` (also used by the mod apps): `types` - several types (`type_` stays = the first one for the old
  callers), every proxy of those types is listed, no type filter first; `reserve_check(sid) -> reason`
  (`chains_model.reserve_problem` for a reserved hop): a proxy with a reason is gray with it under the row and is
  never checked ("Отметить видимые" skips it), one already in the set may still be unchecked. `result` = `{"name",
  "proxies", "types"}` (None - cancelled). `new_set` / `update_set` get `types`. `pick_set(..., types=,
  reserve_check=)` passes them on.
- Hop menu checkbox "⚡ Самый быстрый (по пингу)" (`set_hop_fast`; a proxy hop with auto-pick possible, not the
  node hop, not hops 2..N of a service chain; a pinned 🔒 hop - the status says it works after unpinning). The
  hop-1 auto-pick menu is no longer disabled in an ordinary chain (`node_index` 0 means "no node hop").
- Hop menu checkbox "🛡 Резерв (приватная копия WG/AmneziaWG)" (`set_hop_reserve`; hops 2..N of an ordinary chain,
  a WireGuard / AmneziaWG proxy): checked first on a copy - a ValueError goes to the status line and nothing
  changes; then the running nodes it would stop (`nodes_to_stop` of the would-be reserved hop, minus the proxies
  with a `reserve_problem` - they are not reserved) are listed in a yes / no question; no - nothing changes.
  Reserve and "🔌 Через свой сокет узла" exclude each other: turning one on drops the other (the model), the status
  says so. Stored with `commit` (merged).
- `HopPicker` / `pick(..., chain_id=)`: a node with NODE "reserved" of another chain is grayed "зарезервирован
  цепочкой <name>" (`chains_picker.reserved_problem`; `hop_problem` does not check the reserve); the window passes
  its chain id when adding, replacing and changing the type of a hop. `PoolPicker` / `pick_pool(..., data=)` pass
  the "chains" data to `pool_candidates`, so a proxy reserved by another chain of the data is grayed too.
- `chain_strip` (fastest favorites): `HopView` has `cands` ([{"sid", "name", "ok", "ms"}] - the Watcher measures
  of the hop from the state "cands", the name from NODE_LIST), `fast` (`hop_fast`), `reserve` (`hop_reserve`),
  `fav` (the name of the bound set, "Все VLESS" too; "" - none), `fav_n` (its pool size), `reserve_n` (len
  `reserve_pool`), `reserve_ok` (of them in the state "reserved"); all in `view_to_dict` / `view_from_dict` (old
  dicts without them read as empty / False / 0).
- Hop note, in this order: the base ("через :1262", socket) · `⭐ <favorites> · N` (was `🔄 набор "<name>" · N`)
  or "🔄 авто из N" · "⚡ быстрейший · N мс" (the ping of the current proxy from "cands"; not measured -
  "⚡ быстрейший") · "🛡 резерв N (подтверждено M)". The compact strip shortens them when drawing
  (`compact_note`): "⭐ <name, 12 chars>", "⚡ N мс" / "⚡", "🛡 M/N"; a note without these fields is drawn as it came.
- Hop tooltip: "Кандидаты (замер):" and a line per candidate "▶ <name> · ок · 120 мс" (▶ - the current one,
  ◦ - the others; "нет" - not working, "?" - unknown).

## Chain from favorites (mod apps, 09.11.2026)
The goal "discord.exe -> the fastest VLESS of my favorites -> the fastest reserved WireGuard / AmneziaWG of my
favorites -> internet" in a few clicks from the mini editor of an application.
- "⚡ Цепочка из избранного…" in the head of the mini editor (`AppsConsole.favorites_chain(sys)`): step 1 -
  favorites for bridge1 (VLESS): `sets_for(chains, "vless")` with their counts, or "＋ Новое избранное VLESS…";
  step 2 - favorites for the exit: `sets_for(chains, "wireguard", hop_=<reserved proxy hop>)` (the built-in "Все
  WireGuard" / "Все AmneziaWG" and the user sets with WireGuard or AmneziaWG), or "＋ Новое избранное WireGuard +
  AmneziaWG…". A step is `apps_chain_chooser.SetChoice` (`pick_set_choice` -> a set id | `NEW_SET` | None); a new set
  is made in `chains_picker.SetPicker` (above); step 2 passes `types=["wireguard", "amneziawg"]` and
  `reserve_check` = `reserve_problem(sid, nodes, apps, chains, "")`; a cancelled SetPicker goes back to the list.
- Then on a FRESH "chains": the new sets (`new_set(..., types=)`), a chain [hop 1: the first VLESS of the set,
  `bind_set` + fast; hop 2: the first reservable proxy of the exit set (no `reserve_problem`), reserve + `bind_set` +
  fast], owner = the app sys, name "<App> · избранное" (a taken one gets " 2"), a port; the running nodes
  `nodes_to_stop(chain, 1)` are asked first (none - no question; "no" - nothing is stored); stored with
  `save_merged(base, mine, prefer="mine")`; the chain goes first in the app's chain subgroup (as `use_chain`), the
  mini editor opens. A set without VLESS / without anything reservable (an app subgroup, reserved by another chain -
  a reserved hop holds its WHOLE pool) - the reason in the status line, nothing stored.
- Hop menu of the mini editor (a created chain): "Избранное ▸" (`sets_for(chains, type, hop_=h, nodes)` "<name>
  (<count>)", "Без избранного (свой пул)", "＋ Новое избранное <type>…" - a reserved hop: WireGuard + AmneziaWG with
  `reserve_check`; the new set is bound at once), "⚡ Самый быстрый (по пингу)" (`set_hop_fast`), "🛡 Резерв"
  (`set_hop_reserve`, hops 2..N; the running nodes of `nodes_to_stop` asked first). A ValueError of the model goes
  to the status line. "Избранное ▸" is disabled for a group hop, the node hop, a socket hop and a service chain. No
  "🔌 через сокет" in the mini editor (open question to the user).

## Decisions of the user 09.11.2026 (after the windows)
- A WireGuard / AmneziaWG node that rides a chain as its exit (NODE chain_bridge) is not reserved: the host refuses
  NODE_RESERVE with "узел едет по цепочке <name> - резерв невозможен" (`ProxyInstance.reserve_refusal`), the mod
  grays it (`chains_model.reserve_problem`: "узел едет по цепочке <name>: не резервируется").
- A probe of the mod chains (`ChainsWatcher._probe`) makes up to `PROBE_TRIES` = 3 tries (lost packets are not
  "down"), every try of one probe with its pauses (`PROBE_RETRY_PAUSE_S`) within `PROBE_BUDGET_S` = 15 s: a try
  gets at most its timeout (VIA_PROBE_S / PROBE_S) and its share of what is left. The callers no longer retry on
  their own (the full probe of `_check`, the current port of fast hop 1, the live bridge search).
- Tooltips of the hop menu entries "🔌 Через свой сокет узла", "⚡ Самый быстрый" and "🛡 Резерв" explain them
  (`tooltip.MenuTips` on <<MenuSelect>>; texts `socket_tip`, `fast_tip`, `reserve_tip`).
- Pickers of the mod chains (`HopPicker` / `PoolPicker` / `SetPicker`, live bug 09.11.2026: every click rebuilt
  the whole list - ~250 rows, blank for ~0.6 s): a row is built once and cached (`_row_cache`, rebuilt only when
  its item or problem changed); a click repaints only its rows (`refresh_marks` / `_paint`), a filter / search
  re-packs the cached rows in order. A click costs ~3 ms instead of a full rebuild.

## A hop of several favorites (model)
Decision of the user 09.11.2026: a hop of a chain is either one proxy or SEVERAL favorites sets at once; the
auto-pick takes from the union of the chosen sets.
- Storage: `"sets": ["set-3", "all:vless", ...]` in the hop (user and built-in ids, in order, no repeats) and
  `"set"` = the first id for old readers; both keys only while some set is chosen. An old hop with only `"set"` is
  read as `[set]`; a `"set"` that differs from the first of `"sets"` (rebound by an old writer) wins.
  `chains_model.hop_sets(h) -> list[str]`.
- `set_union(data, set_ids, nodes=(), types=None)` - the members of the sets in the order of the sets, no repeats
  (built-in ones by NODE_LIST), `types` - only proxies of those types. `set_size(data, set_id, nodes)` - the number
  of proxies of a set.
- `sets_by_type(data, nodes)` -> `[(type, [set, ...])]` in HOP_TYPES order: "Все <type>" first, then the user sets
  by name; a set of several types is in the group of its first type; every item is a copy with `"n"` (its size);
  a group without proxies of its type and without user sets is left out.
- `sets_problem(chain, index, set_ids, data, nodes) -> str` ("" - allowed): an unknown set, a type not allowed at
  that place (`type_problem`), mixed types in a plain hop ("в обычном звене нельзя смешивать типы: ..."), a group
  hop, hops 2..N of a service chain. Allowed mixes: a reserved hop (every set has WireGuard / AmneziaWG; the pool
  takes only those), a socket hop (any types), WireGuard + AmneziaWG on hops 2..N of an ordinary chain (a reserve
  to be turned on), and sets that all contain the hop's own type (the pool is narrowed to it). Works for one set.
- `sets_need_reserve(chain, index, set_ids, data, nodes) -> bool`: hop 2..N of an ordinary chain, not reserved and
  not a socket hop, every type of the sets in RESERVE_PROTOS and AmneziaWG among them - the window asks to turn the
  reserve on, listing `nodes_to_stop(chain, index, nodes, pool=set_union(...))`.
- `bind_sets(data, chain, index, set_ids, nodes)`: `[]` - unbind all (the hop keeps its last pool as its own); else
  ValueError(sets_problem) or: auto on, "sets"/"set", the pool = the current proxy + the union of the types the hop
  takes; the current proxy stays when it is in the union, else the first of the union takes the place
  (ValueError "в наборах нет прокси" when the union is empty with NODE_LIST; without NODE_LIST and a built-in set
  the proxy is kept). The stored "type": the one type of the sets; mixed sets - removed (`hop_type` falls back to
  the proto of the proxy). `bind_set(data, chain, index, set_id, nodes)` stays the compatible one-set form: the
  hop keeps its proxy and own type, the set must fit (`set_fits`), "" - unbind.
- `sync_sets` (from `refresh`) recomputes the pool of a hop from ALL its sets and drops from "sets" a set that is
  unknown or no longer fits (a stored type not among its types; a reserved hop and a set without WireGuard /
  AmneziaWG). `remove_set` removes the id from "sets" of every hop and returns the number of hops it touched;
  `set_users` counts "sets"; `replace_hop` keeps the sets of the place; turning "socket" on unbinds them;
  `normalize` drops repeats, junk and unknown user ids from "sets"; `merge3` takes the "sets" of a hop as one value
  (never merged item by item). `reserve_pool` / the Watcher need nothing new (they take the pool).
- `chain_strip`: `HopView.fav` = the names joined with " + " (two names, then "+ ещё N"), `fav_n` = the size of the
  union, new `fav_ids` (list, in `view_to_dict` / `view_from_dict`, old dicts -> []). The note
  "⭐ Набор VLESS · 38" / "⭐ Набор A + Набор B · 50"; compact with several sets "⭐ 2 набора · 50".
- Backups: the sets live in settings.json "chains" -> "sets", carried whole by `create_backup_archive` /
  `restore_encrypted_backup` (tests/test_backup_chains_sets.py); after a restore the host sends
  `EVENT backup_restored` and the mods chains / apps re-read "chains".

## A hop: one proxy or several favorites (windows of the mod chains)
Decision of the user 09.11.2026: a hop of the mod chains is either ONE proxy or SEVERAL favorites sets; this is
the first choice.
- New hop ("( + )" left / right) and "+ Новая цепочка": first the small modal `chains_picker.KindChooser`
  "Что поставить в звено?" with two large variants - "● Один прокси" (then `HopPicker` as before) and
  "⭐ Наборы избранного" (then `SetsChooser`); the same for hop 1 and hops 2..N; keys 1 / 2, Esc cancels.
  `ChainsConsole.add_hop(cid, side, pick=, first=, choose=, ask=)` / `new_chain(pick=, first=, choose=, ask=)`:
  `first` - "proxy" / "sets" / a callable instead of the modal (a caller passing only `pick` means one proxy).
- Sets for a new hop: ref = the first member of `set_union` that may take the place (`hop_problem` on the hops
  with a placeholder, a node reserved by another chain; a reserved hop - `reserve_problem`), for hop 1 a running
  one first; then `bind_sets`. When `sets_need_reserve` (AmneziaWG on hops 2..N) - the question "Включить резерв?"
  with the running nodes of `nodes_to_stop(pool=set_union(...))` (minus the not reservable ones): no - the hop is
  not created / the sets are not set; yes - `set_hop_reserve(..., True)` and `bind_sets`. A ValueError of the
  model -> the status line, the data go back to the copy taken before; stored with `commit` (merged).
- `chains_picker.SetsChooser(parent, groups, selected=[ids], problem=fn(set_id)->str, size=fn(set_id)->int,
  types_title=fn(set)->str, colors=, title=, scale=, on_new=fn(types list)->set dict|None, union=fn(ids)->int)`
  (`pick_sets(..., factory=)`): every set at once, grouped by the proxy type (`chains_model.sets_by_type`; the
  header "<Type> · N" with "Отметить все" / "Снять все"); a row - the check, the name, under it the types,
  "N прокси", "встроенный". Rows and headers are built once and cached, a click repaints only its row, the search
  re-packs them. A header click - the visible sets of the group. "Отметить видимые" / "Снять видимые". A set with
  a `problem` (`sets_problem(chain, index, [id], ...)`) is gray with the reason and never checked; a checked one may
  be unchecked. Bottom "Выбрано: N наборов · M прокси" (M = len `set_union`). "＋ Новое избранное ▾" - SetPicker +
  `new_set`, the new set appears in its group checked. "Выбрать" (nothing checked - stays open) / "Отмена";
  `result` = the ids in the order of checking, None - cancelled.
- Hop menu, at the top: the mode block - radio "● Один прокси" (`single_proxy`: `bind_sets([])`, the hop keeps
  its current proxy and its last pool as its own) and "⭐ Наборы избранного…" (`choose_sets`: SetsChooser with
  `hop_sets` checked, the result -> `bind_sets`, the reserve question as above); a disabled caption
  "Наборы: A + B · N" (N - the pool of the hop); "★ Управление избранным…". The cascade "Избранное ▸" is gone.
  Disabled for a group hop, the node hop, a service chain; a socket hop - "Избранное: свой пул (разные типы через
  сокет)". Tooltips (`MenuTips`): `mode_proxy_tip`, `mode_sets_tip`.
- "★ Избранное" (`SetsManager`): the number of hops per set by `set_users` (counts every id of "sets").
- Not yet in the mini editor of the mod apps: it keeps the one-set menu (`bind_set`); a hop with several sets made
  in the mod chains is shown there by the view of the mod chains.
