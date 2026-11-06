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
