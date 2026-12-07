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
    #     else a mod with "carries_traffic" -> SHOW only, return UPDATE_PENDING (13.11.2026: never drop working
    #         connections for newer code - the mod offers "Обновить сейчас" itself, mod_update.py)
    #     else QUIT (if != "OK": SHOW, return "shown (old version)"), wait until PING stops (<=3 s), start, return "restarted (newer code)"
def restart_mod(m, popen, wait, extra=(), show_on_fail=False, wait_s=3.0) -> str    # QUIT, wait for the port, start
def restart_command(mod_id, background=False) -> list   # helper: frozen `vless2socks.exe --mod-restart <id> [--background]`,
                                                         # dev `pythonw mod_host.py --mod-restart <id> [--background]`
def restart_cli(argv) -> int                             # the helper itself (QUIT waits up to RESTART_WAIT_S = 20 s)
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
  16.11.2026: an enabled service mod lives as long as the host, whatever its autostart setting: `mod_host.ServiceWatch` PINGs it every 15 s, starts it again (`--background`) after 2 missed rounds (a failed start backs off 30/60/120/300 s), and the host QUITs it on exit (the chains / apps TUN ride on the host's nodes, which go down with it).
- `carries_traffic` (optional, default false; 13.11.2026): the mod holds live connections (chains, the TUN of
  applications). Newer code on disk is never applied by itself: open_mod only shows it; the mod compares its loaded
  code stamp with the disk every ~10 s (mod_update.is_stale) and shows a line "code updated, working connections kept"
  with "Обновить сейчас" - after a question it starts the detached helper (mod_update.spawn_restart ->
  `--mod-restart <id>`) that QUITs it and starts it again (`--background` when its window was hidden).
  Set for "chains" and "apps".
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
- 17.11.2026: QUIT - the mod sets "quitting" first (`_begin_quit`): `PING` answers `QUITTING` while it exits, and
  the control port is closed at once (not after its chains / TUN stopped). Every client treats a reply other than
  `OK` as not alive; `ensure_running` waits for a `QUITTING` copy to free the port (<= `QUIT_WAIT_S` 10 s), then starts.
- 17.11.2026: instance lock (`mod_host.InstanceLock`). Every copy of a mod, once it bound its control port, writes
  `runtime/mods/<id>/instance.lock` = `{"pid", "created", "name"}`. It starts its traffic work (Watcher:
  `kill_orphans`, the chains, the TUN) only after the copy named in the lock before it is gone. "The same process" is
  checked by pid, creation time and exe name (a reused pid is never touched). It waits at most `PREVIOUS_WAIT_S` =
  30 s, then kills only that process. The control port answers meanwhile (the wait runs in a thread). The lock is
  removed at exit (atexit; the chains mod also right before its forced exit in `_exit_soon`), only while it still
  names this copy. `mod_host.restart_cli` before QUIT writes the pid listening on the control port into the lock when
  the running copy has none (older code; `adopt_running`). The profiles mod takes the lock but waits for nothing (no
  traffic).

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

## Egress: never the physical adapter while a VPN client runs (12.11.2026)
The TUN takes all IPv4 of the PC (four /2 routes). Its `MATCH,out` egress through Wi-Fi / Ethernet goes around the
VPN, and LeakGuard StrictFirewall blocks it - the whole PC loses the network (incident 11.11.2026: the TUN came up
before Happ, egress = Wi-Fi; LeakGuard SPEC §11 items 6 and 10). `vless2socks/app_tun.py`:
- `choose_egress()` (both start paths, after the old TUN is stopped): the first tunnel that is Up of a registered VPN
  client (by priority) is the egress; else `previous_egress()` (Find-NetRoute). A registered client is running (its
  process or its TUN adapter in any state) but its tunnel is not up, and the egress would be a physical adapter or
  auto-detect -> `EgressUnsafe` (an `AppTunError`): nothing is started or written, the old TUN stays down; the text
  goes to the mod window ("Happ запущен, а его TUN не поднят - ... Повтор, когда VPN подключится").
- `egress_problem(egress)` / `AppTunManager.egress_problem()`: a running TUN started by this process must be
  restarted when a registered tunnel is up and is not its egress (the client started after the TUN, or a client with
  a higher priority came up), or when its egress is physical while a client runs.
- Watcher (`apps_watcher.py` step 6): checks `egress_problem()` on every step of a running TUN with unchanged rules
  and restarts it (no back-off); after an `EgressUnsafe` refusal it retries at once when `app_tun.vpn_tunnel()`
  sees a tunnel (not after the back-off).
- Detection is native and cheap (every 10 s): `list_interfaces()` = GetIfTable2 (alias, description, type,
  HardwareInterface, OperStatus Up); physical = HardwareInterface + type Ethernet (6) / 802.11 (71) and not virtual by
  name / description (`amneziawg.is_virtual_adapter`); `process_names()` = Toolhelp snapshot.

VPN client registry `app_tun.VPN_CLIENTS` (`VpnClient`: name, processes, interfaces = exact adapter aliases,
descriptions = case-insensitive substrings of the adapter description, priority - lower wins):

| name | processes | interfaces | descriptions | priority |
|---|---|---|---|---|
| Happ | `Happ.exe` (the service `happd.exe` runs while disconnected too - not counted) | `happ-xray` | `Happ Tunnel` | 10 |
| Throne | `Throne.exe`, `ThroneCore.exe` | `throne-tun` (string in Throne.exe) | `throne`, `sing-tun` (sing-box default) | 20 |

How to add a client: one `VpnClient(...)` entry in `VPN_CLIENTS` (+ a test in `tests/test_app_tun.py` EgressTest),
or without a build - `settings.json` `"app_tun_vpn_clients": [{"name": "WireGuard", "processes": ["wireguard.exe"],
"interfaces": ["wg-home"], "descriptions": [], "priority": 30}]`; an entry with the name of a built-in client replaces
it (e.g. another priority). Our own `v2s-apps` is never a client's tunnel. The task scripts (`task.ps1`,
`helper.ps1`) are unchanged: the installed scheduler task stays "ok"; the fix works after vless2socks restarts.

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
- Split-tunnel exit (17.11.2026, chain-24 / chain-25 WorkProxy; **pinned-target rule 04.12.2026**): when the way behind the probed port (the chain port
  or `probe-N`) ends at a node via its own socket whose xray config has a WireGuard outbound with AllowedIPs that do
  NOT contain `0.0.0.0/0` / `::/0` (split routing), `probe` does not ask the internet targets (they leave such a node
  by its fallback, not by the chain) but `probe_split`.
  - **Правило (решение пользователя 04.12.2026)**: **запрещено перебирать произвольные адреса из `AllowedIPs` (`/32` или `.1` подсетей) и запрещено стучаться на порт `22` (SSH)** - отправка `HEAD / HTTP/1.0` на порт `22` сторонних корпоративных машин (как `192.168.1.220`) вызывает `RST` от `sshd` и выглядит как сканирование сети.
  - `split_targets(routes)` возвращает **только** явно закреплённые приватные IPv4-адреса - по умолчанию `SPLIT_DEFAULT_HOSTS = ("192.168.1.138", "192.168.1.110:8080")` (при необходимости переопределяется ключом `split_probe_targets` в `settings.json`), и только если адрес действительно покрыт маршрутами `AllowedIPs` данного WG-узла; иначе `[]` (fail-closed, без отката к перебору `AllowedIPs` или интернет-пробе).
  - `probe_split` ходит только по `SPLIT_PORTS = (80,)` (`GET / HTTP/1.1` с `Host: <ip>` и `Connection: close` через `_split_hello`, т.к. nginx на стенде может рвать `HEAD` пустым ответом `444`; порт `22` заблокирован в `SPLIT_FORBIDDEN_PORTS` даже при явной передаче); ok как только пришёл хотя бы один байт ответа (после чего сокет сразу сбрасывается). `build_chain_config` notes the exit node of the ports (`exit_node_port`).

## Watcher (mods/chains/chains_watcher.py)
Every 20 s (the watcher step of the speed preset, below; 19.11.2026) and at once on `wake()`: load "chains" + "apps" -> the chains to keep up = `auto` ones + those in a
subgroup of an apps application with `auto` while apps `watcher` is on -> host NODE_LIST (no answer: change
nothing) -> stopped hop-1 nodes are started with `NODE_START` (once per 60 s per node) -> pick `via` -> start /
restart the chain when it is not running or `signature` (hops, via, port, URLs hash) changed -> probe hops and the
whole chain, write state.json. A failure backs off 30, 60, 120, 300 s. Chains not to be kept up and started by hand
in the window stay up until stopped by hand or the mod exits.
17.11.2026: a step (the parallel chains, `_run_parallel`) waits for a slow chain at most `STEP_WAIT_S` = 60 s; that
chain goes on in its own thread, and while it is still being handled the next steps skip it (and never stop it) - one
chain is never handled twice at once (`_busy`).

### Lean startup: on-demand start of pool candidates (16.11.2026)
With the host setting `lean_startup` (default on, `chains_model.lean_reserve`; SYSTEM_PROFILE_SPEC.md 27.7) the host
Watcher keeps up of the chain pools only the refs / prefs of the hops and units plus `chains_bridge_reserve` spares
per chain. The mod therefore starts more itself: a unit in killswitch whose running pool is empty (`pool_empty`) or
silent (`pool_silent`) - `Units._start_more`; a plain chain whose auto hop 1 has no working running candidate -
`Watcher._start_on_demand`: the next stopped candidates of the pool (never tried first, not refused lately),
`chains_model.ON_DEMAND_START` (2) per round through `NODE_START`, no more while one is not shown running
(`ON_DEMAND_GAP_S` 60 s). Logged `<chain>: ... starting on demand: <sids>; reason=pool_empty`. Lean off - nothing.

### The Watcher's stop-list / pauses vs. the auto-pick (18-19.11.2026)
A node the host Watcher paused (it did not come up several times) or the user put on its stop-list
(`node_backoff`, runtime/watcher_backoff.json, read-only by `chains_model.watcher_hold`: "узел в стоп-листе Watcher" /
"узел на паузе Watcher до HH:MM") is out of the auto-pick pool of the chains for the time of the hold (18.11.2026:
`pool_candidates` "why", the lean start's spares, `donor_problem` -> `watcher_hold`). 19.11.2026 (`chains_model.picked_hold`,
bug: a sub of "Резервный узел" stayed on a paused node, the mod kept starting it): a hop / unit that picks its node
itself (auto, a dynamic bridge pool, not 🔒) also LEAVES its current held node - it is never started for it
(`chains_units._unit_hold`, `Watcher._hop1_hold`), hop 1 / the unit re-picks another live node of its pool; none -
it waits dead: a unit in killswitch (a unit the donor of hop 1 opened stays open - `Units._donor_open`), the main
node / Р1 / Р2 get the donor (below), a plain chain with an auto hop 1 is stopped (log `reason=watcher_hold`). Its
stored ref is only the last pick; after the hold the node is in the pool again (nobody is moved back). A hop the user
set (fixed / 🔒, a manual unit bridge) keeps its node - the web scheme marks it "⛔ Watcher" (`texts.ts` `hold_tip`).
Known gap: an auto hop 2..N leaves a live held node only when it fails (no proactive re-pick there). Tests:
webui_proto/backend/test_watcher_hold_pool.py.

### Reserve node 2 and the out-of-queue donor (18.11.2026)
The full contract: webui_proto/docs/RESERVE2_DONOR_CONTRACT.md (Р1 - webui_proto/docs/RESERVE_CHAIN_CONTRACT.md).
- "Резервный узел 2": the second service reserve chain (slot 2, member id `"@reserve2"`, chain flag `reserve_node: 2`,
  settings `reserve2 {enabled, default_all}`, both false; the final switch = `parallel_nodes` AND `reserve2.enabled`).
  `Watcher.reserve_rcs = {1: rc|False, 2: rc|False}` (`reserve_rc` = slot 1); `parallel_members` turns either id into
  `socket:<port of that slot>` and skips it while that reserve chain has no port or `reserve_member_problem` says so.
  One hop may hold both "@reserve" and "@reserve2" (decision of the user 18.11.2026); never the same id twice, never
  itself, never a cycle (`reserve_loop`).
- "Донор прокси вне очереди": settings `donor_nodes` (bool, no key - true; independent of `parallel_nodes`). Only the
  main node and the running Р1 / Р2 (`donor_recipient`). A level dead as a whole (its own proxy and every reserve)
  for `DONOR_HOLD_S` 6 s, after the re-pick / the main node's fallback found nothing -> a live working proxy of
  ANOTHER chain (a proxy, never a chain port) as the LAST member of the ladder (`member`; hop 1 of a plain chain with
  no live bridge - `via`, as `_fallback_via`). Memory only (`Watcher._donors`): no settings write, no ref change, no
  BridgeClaims claim, not counted in `MAX_PARALLEL`. Released when an own member is ok for `DONOR_RELEASE_S` 60 s
  (`reason=donor_release`); a dead donor is bad for `DONOR_BAD_S` 120 s and the next one is taken (`donor_rotate`);
  dropped at once on `donor_problem`, a change of the recipient's hops or the setting off.

### Shared VLESS for Main & Reserve, gradual convergence & reserve signals (23.11.2026)
The full contract: `webui_proto/docs/SHARED_VLESS_MAIN_RESERVE_CONTRACT.md`.
- Setting: `settings.json` `"main_reserve_shared_vless"` (`chains_model.SHARED_VLESS_KEY`, bool, no key -> `true`; only
  explicit `false` disables it; `GET/PUT /api/settings/main_reserve_shared_vless`, switches in ⚙ of Chains and ⚙ of
  the mods bar). Scope: **only** `{Главный узел, Р1, Р2}` (`is_main_or_reserve`) and **only** `vless` proxies
  (`is_vless_node`). Ordinary chains, non-VLESS protocols (WireGuard / AmneziaWG / OpenVPN / SOCKS5) and distinct units
  of the same chain stay strictly exclusive.
- Shared VLESS occupancy: `chains_model.bridge_holders(..., nodes=nodes)` / `bridge_taken` / `pool_candidates` and
  `chains_units.BridgeClaims` (`_Claim.shared`, `holders(sid)`, `busy_set(..., shared_sids=...)`) allow Main and Р1/Р2
  to co-hold the same VLESS bridge without `BRIDGE_TAKEN` or `R_BRIDGE_TAKEN` eviction; `Watcher._level_members` keeps
  shared hop-1 parallel VLESS members.
- Preference for working VLESS: `chains_model.working_vless_proxies` and `shared_vless_target(..., only_sids=...)` rank
  proven end-to-end working VLESS proxies (signaled -> peer `{Main, Р1, Р2}` -> lowest ms; never leaking a dead unit
  `ref` while a donor carries it). `Units._repick` pre-probes preferred VLESS proxies before a full pool sweep;
  `Watcher._repick_hop1` / `_fallback_via` prefer them over raw ping. In `Watcher._donor_assign`, distinct donors are
  still picked first (`lent`), and only when no distinct donor exists may Main and Р1/Р2 share a sole working VLESS
  donor.
- Gradual (staggered) convergence (`mods/chains/chains_shared_vless.py` `SharedVlessCoordinator`): triggered when a
  donor VLESS reaches end-to-end `ok=True` (`note_donor_ready`), when a front chain switches to an eligible VLESS
  sub-chain (`Units._switch_to` -> `_on_subchain_switch`), or by a reserve stability signal. Switching is allowed ONLY
  after end-to-end connectivity to the chain endpoint is confirmed (`ok=True`, target held >=
  `SHARED_VLESS_CONVERGE_HOLD_S` 10 s), strictly ONE Main/Reserve chain at a time (`try_begin_switch` -> `in_flight`),
  followed by post-switch e2e confirmation (`_checked_at > started_at` + matching `via` on plain chains; fresh probe
  with `h.ok = None` / `probed_at = None` on solo front units) plus `SHARED_VLESS_STAGGER_S` 15 s pause (timeout
  `SHARED_VLESS_SWITCH_TIMEOUT_S` 30 s). Multi-unit fronts use `Units.converge_unit` (verifies standby e2e before front
  switch, rolls back restoring `was_kill` on failure). Parallel `Watcher.step()` reloads fresh `data` after
  `_run_parallel` before running signals/convergence.
- Reserve stability signal (`reserve_stable_signal`): when Р1 or Р2 maintains a built working chain (`running=True`,
  end-to-end `ok=True`, all hops True / active unit eligible) on a working VLESS continuously for
  `RESERVE_STABLE_SIGNAL_S` 15 s (any failure resets the timer and revokes the signal), it signals donors and
  sub-chains (`reason=reserve_stable_signal`): clears bad-marks (`_bad_bridges`, `_donor_bad`, Main/Reserve `rrun.bad`),
  clears `_retry_at` and sets `_force` + `wake()` for down/backed-off Main/Reserve peers, and wakes sleeping repick
  workers (`Units.wake_repicks` via per-unit `repick_events` + `run.kick`) so they immediately adopt a real working
  VLESS proxy. Diagnostics live in `STATE[cid]["shared_vless"]` (`{stable_since, signaled_at, signaled_sid,
  converging_to, state}`, ISO strings; cleared via `clear_all()` when toggled off). Tests:
  `webui_proto/backend/test_shared_vless_model.py`, `test_shared_vless_watcher.py`, `api.shared_vless.spec.ts`.

### Speed presets (19.11.2026)
One setting `chains_speed_preset` in settings.json (`max` default; unknown / missing -> `max`), a slider "Скорость
проверок" in ⚙ of the chains window. The single source of truth - `_TABLE` of `vless2socks/chain_speed.py`:
| id | label | active-path probe | reserves | observatory | front burstObservatory | watcher step | CPU, % of all cores |
|---|---|---|---|---|---|---|---|
| max | Максимальная | 10 s | 10 s | 5s | 10s | 20 s | 5-22 |
| fast | Быстрая | 20 s | 30 s | 5s | 10s | 20 s | 4-20 |
| eco | Экономная | 30 s | 150 s | 10s | 20s | 30 s | 3-18 |
| min | Минимальная | 60 s | 600 s | 30s | 30s | 60 s | 2-16 |
- 19.11.2026: the observatory of max is 5s (was 2s), so a silent member of a "Резервный узел" level leaves within
  observatory + 5 s timeout = 10 s (was 7). CPU - estimates by the measurement of 19.11.2026 (lo - a calm network, hi -
  an unstable one; the network matters more than the preset). Details: webui_proto/docs/CPU_PROFILE.md.
- max and fast share the observatory (5s) and the front (10s): switching between them leaves no chain stale; they
  differ only in the probe cadence.
- Live: the active-path / reserve probes (`chains_units` PROBE_EVERY_S / RESERVE_EVERY_S) and the watcher step are
  re-read on the fly (`chain_speed.current()`, cached CACHE_S 2 s). The observatory (`chain_runtime`) and front
  (`chain_front`) intervals go into the xray config only at the chain's start; running chains with another interval -
  `stale` / `pending_restart` of `GET /api/settings/chains_speed`; "Применить сейчас" (`POST
  /api/settings/chains_speed/apply`, `RESTART <cid>...` on the control port) restarts them, their connections drop
  for a few seconds. API: webui_proto/API.md "Speed presets".
- `chain_speed` unreadable -> `chain_runtime.PAR_PROBE_INTERVAL` "5s", `chain_front.PAR_PROBE_INTERVAL` "10s" (= max).
- Front: the burstObservatory intervals stay as they are (decision 19.11.2026: ~0.13 % per front at 10s, ~0.06 % at
  20/30s).
- A process exit / refused / a network change or wake-up are seen at once in every preset; the presets change only
  how fast a SILENT death is noticed.

## Mod control protocol (port 10196)
PING, SHOW, VERSION, QUIT, REFRESH, `EVENT <name> <json>` as in stages 1-4, plus
- `FOCUS <chain id>` -> `OK`: show the window, scroll to / highlight that chain (from the apps mod "Расширенно…").
- `NEW <app sys> <proxy sid>` -> `{"ok": true, "id": "chain-3"}`: create a chain for an application (hop 1 = the
  app's vless group when it has one, else the first running VLESS proxy; hop 2 = the proxy), used by the apps mod
  when the chains mod runs; the apps mod can also create it itself through `chains_model` and send `REFRESH`.
- `START <chain id>` / `STOP <chain id>` -> `OK` / `ERR <reason>`; `STATE` -> JSON of state.json.
- `RESTART <chain id> [<chain id> ...]` (19.11.2026, speed presets "Применить сейчас") -> `{"ok": true, "queued":
  [...], "unknown": [...]}`: the Watcher restarts the xray of those chains (plain / front + units) on its next step.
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

## Web UI of the tab (webui_proto/, step 6, 14.11.2026)
- The window header has "🌐 Новый интерфейс" (`chains_texts` `webui_btn`): it starts the web UI of the tab in a
  SEPARATE process (pywebview and Tk both want the main thread) and never waits on it
  (`chains_console.webui_command()` / `open_webui()`, `subprocess.Popen`, CREATE_NO_WINDOW):
  dev - `<webui_proto/.venv or .venv>/Scripts/pythonw.exe webui_proto/backend/app_window.py --mode live`;
  frozen - `vless2socks.exe --webui chains`. A second click is handled by app_window itself (single instance:
  it reuses its running server on 8765). No venv / no built `webui_proto/frontend/dist` -> the status line says
  how to build it, nothing starts.
- `--webui <tab> [--mode live|sandbox] [--server-only] [--port N]` (`main.run_webui`, dispatched first in `gui.py`
  main and in `main.main`, as `--mod`): imports `app_window` (dev: from `webui_proto/backend`, frozen: bundled)
  and calls `app_window.run(mode, port, server_only)`; no main GUI, no tray, no proxy. Tabs (15.11.2026): `main`,
  `chains`, `profiles` (with `webui_default=True`, all windows and mods open in web view by default; `webui_proto/docs/main/SPEC.md` §2.15).
- Packaging: `vless2socks.spec` bundles `webui_proto/backend/*.py` (not tests, not `backend/data/`) as hidden
  imports, `frontend/dist` as data -> `webui/dist` (`<exe dir>/webui/dist` wins over `sys._MEIPASS/webui/dist`),
  pywebview (WinForms + EdgeChromium via pythonnet) through the hooks of pyinstaller-hooks-contrib;
  `build.bat` builds the frontend (`npm ci` when node_modules is stale, `npm run build`) before PyInstaller and
  stops on failure. Pins (fastapi, uvicorn, sse-starlette, pywebview) in `requirements.txt` = `webui_proto/.venv`.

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
- 19.11.2026 (web section of the mod only, `webui_proto/backend/main_ui/mod_apps.py`): settings `apps_chain_clone`
  (bool, no key - false). Off - choosing an ordinary chain connects the app to that chain itself, no copy (as above);
  on - the app gets its own copy (`clone_chain`, owner = the app sys, its own port; `clone_of` finds it again, so a
  second choice takes the same copy). Service On-Bridge chains are always copied. The web ⚙ of the section shows it
  inverted ("Подключать к цепочке без дубля"); the Tk window (`apps_console.use_chain`) does not read it.
  webui_proto/docs/main/api_mod_apps.md.

## Host
- IPC `NODE_CONF <sid>` -> `{"ok": true, "sid", "name", "proto", "url"}` / "no such node": the proxy URL for a hop
  2..N (the chains mod needs it to dial that server through the previous hop). Added to `HOST_IPC_COMMANDS`
  and the IPC whitelist; it is QUIET (the URL holds secrets - never logged).
- NODE_LIST `"key_hash"` (copies of AmneziaWG, 11.11.2026): for a WireGuard / AmneziaWG proxy the first 12 hex
  chars of sha256 of its private key (`secret_key` of `parse_proxy_url(url, strict=False)`), `""` for any other
  proxy or a link that does not parse; cached per URL. The key itself is never sent or logged. Proxies with the same
  `key_hash` share one key and knock each other's sessions off.
- IPC `NODE_DELETE <sid> [<sid> ...]` -> `{"ok": true, "deleted": [sid], "refused": [{"sid", "reason"}]}`: the host
  deletes these proxies like the UI (`_remove_instances`: processes stopped, configs, groups, workspaces cleaned), no
  dialog - the mod asks the user first. Refused: unknown sid ("no such node" / "sid is not unique"), a protected
  (pinned) node (its `protected` reason), a node reserved by a chain (its reserve reason). A request that would
  leave no proxy is refused whole: `{"ok": false, "error": "cannot delete the last proxy", "refused": [...]}`; empty
  args / a sid with whitespace -> `{"ok": false, "error": "bad arguments"}`. One host log line (count + names).
  `HostAPI.node_delete(sids)` (timeout 30 s); None = host down or older (UNKNOWN).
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

## Favorites bridges of service chains and On-Bridge only by chains (10.11.2026)
Decisions of the user 10.11.2026, SYSTEM_PROFILE_SPEC.md 15.8 A and B (C - failover sub-chains - is a separate
section). Supersedes "On-Bridge via chains (stage 2)" where it names: the classic flag is no longer set, AmneziaWG
rides the chain, hop 1 may take favorites sets.

**A. On-Bridge only by service chains (host, gui.py).**
- No path sets `"on_bridge": true` any more. `ProxyInstance.set_on_bridge(True)` (old callers, the proxy tab) and
  `VlessApp._set_on_bridge_many(insts, True)` (old selection entry) go to `_onbridge_set_many` (the service chain);
  off removes the chain and clears a classic flag left from old data (its bridge history stays, 15.4). The card
  menu, the selection menu, the proxy tab checkbox, NODE_SET_ON_BRIDGE and the bridge setup dialog already used
  the chain; the classic BridgeSetupDialog is reached only by a node still classic (not moved).
- Start: `VlessApp._onbridge_auto_migrate()` from `_load_saved_data` (after `_migrate_bridge_ports` and the apps
  legacy move): a node with the classic flag (not a bridge, no service chain) -> `_onbridge_migrate()` (the same
  move as the menu: `onbridge_migrate.backup` -> `backups/onbridge_<time>/`, `migrate` with the live cfgs,
  `save_all`, `chains_model.save`, REFRESH to the mod - at the first start the mod is not up yet, the line
  "mod does not answer" is logged and the mod reads "chains" at its own start). Logged with i18n
  `onbridge_auto_migrated`; a plan with nothing to move logs the reason per node and makes no backup. Nodes that
  cannot move (OpenVPN, no bridges, no sid) stay as they are and are tried again at the next start. An exception
  never stops the start.
- AmneziaWG: `make_onbridge_chain` accepts it (node hop, its own mihomo dials through the chain's bridge port -
  "AmneziaWG as a hop 2..N"); `onbridge_migrate` moves it (`OWN_PROCESS` = OpenVPN only). Verified by
  tests/test_onbridge_favorites.py (`test_amneziawg_rides_the_chain_openvpn_does_not`,
  `AmneziaMigrateTest`).
- OpenVPN: On-Bridge is not available, no classic fall back. `ProxyInstance.onbridge_refusal()` -> i18n
  `onbridge_openvpn` ("недоступен для OpenVPN (свой процесс OpenVPN не умеет ехать по мосту цепочки)") or "".
  Card menu: the item is "⛓ On-Bridge через цепочку - <reason>" and disabled; proxy tab: the checkbox disabled
  with the reason in the tooltip; the selection menu skips it with the reason in the log / status line
  (`_onbridge_set_many` -> `errors`); the SystemProfile card of the mod profiles (`mods/profiles/dialogs.py`,
  NODE_LIST `proto`) - the same gray item. IPC `NODE_SET_ON_BRIDGE <sid> 1` -> `{"ok": false, "error": "<reason>",
  "sid": ...}`. The model text (`make_onbridge_chain` ValueError) and the migrate skip `WHY_OWN`:
  "OpenVPN: On-Bridge недоступен - свой процесс не умеет ехать по мосту цепочки".
- `_onbridge_nodes()` (NODE_LIST-like dicts of the host for the model) has `"on_bridge": shows_bridge(inst)` as
  NODE_LIST does (true for a node with a service chain / riding a chain too).

**B. Hop 1 of a service chain: the group 🌉 Bridge or favorites sets (chains_model).**
- Storage (hop 1, besides `pool_source: "bridge"`, `pool`, `pool_exclude`, `pref`): `"bridge_src": "sets"` and
  `"sets"` / `"set"` (as any hop with favorites, `hop_sets`). No `bridge_src` (or no set left) = the group
  🌉 Bridge (old data unchanged). `normalize` keeps `bridge_src` only on hop 1 of a service chain with sets;
  `pool_source: "bridge"` stays the marker of that hop in both modes (replace_hop, hop_auto, ... unchanged). In the
  sets mode the hop has no stored `type` (any proxy type may be the bridge: hop 1 always uses the bridge's own
  socket).
- `bridge_source(hop) -> "group" | "sets"` (`BRIDGE_SRC_GROUP` / `BRIDGE_SRC_SETS`).
- `bridge_unfit(node, own, data=None) -> str`: unknown, the node itself, a proxy that is On-Bridge itself (NODE_LIST
  `on_bridge`, or its own service chain in `data`), a proxy that rides a chain (`chain_bridge`). The SystemProfile
  geo rule (no RU / BY, unknown country refused) stays in `pool_candidates` / the Watcher for both sources.
- `onbridge_sources(data, chain, nodes)` - every bridge the source offers BEFORE `pool_exclude` (the windows: a tick
  per bridge): the group without the node, or `set_union` of the sets (any type, in the order of the sets) minus
  `bridge_unfit`. `onbridge_pool(data, chain, nodes)` - the pool now: the sources, `pref` first, minus
  `pool_exclude`.
- `effective_pool(hop, nodes, own)` in the sets mode = the stored `pool` (computed from the sets), `pref` first,
  minus `pool_exclude` / `own` / `bridge_unfit` (no `data` needed: the Watcher's `_pool` / `_sync_pool`, the
  `left` re-pick, `pool_candidates`, `chain_strip` are unchanged and idempotent with it).
- `sync_sets` (every `refresh`, so every Watcher step and edit) handles hop 1 of a service chain
  (`_sync_bridge_sets`): unknown sets leave `sets`; no set left -> `bridge_src` dropped (back to the group - a set
  deleted in "★ Избранное" never leaves the node without a pool); the sets mode -> `pool = onbridge_pool(...)`
  (a built-in set needs NODE_LIST). A set edit changes the pool at the next step; a current bridge that left
  it is re-picked at once (the Watcher's "left the pool" path).
- `sets_problem(chain, 0, ids, ...)` of a service chain allows any set and mixed types (`_sets_types` -> any);
  hops 2..N stay `SERVICE_LOCKED`. `hop_problem` on hop 1 in the sets mode refuses only `bridge_unfit` ("мост
  служебной цепочки: ..."); in the group mode the 🌉 Bridge flag rule stays.
- Edits (all: KeyError - the node has no service chain; ValueError with a Russian reason - nothing changed; with
  NODE_LIST the pool must not become empty; the new bridge `_bridge_ref`: the current one while in the pool, else
  `pref`, else the first RUNNING pool member, else the first):
  - `set_onbridge_source(data, node_sid, source, set_ids=None, nodes=())` - "group" (sets dropped; `NO_BRIDGES`
    when the group is empty) or "sets" (`NO_SETS_CHOSEN` "выберите хотя бы один набор избранного", a
    `sets_problem`, `NO_SET_BRIDGES` "в наборах нет прокси, годных как мост"); returns hop 1.
  - `add_onbridge_sets(data, node_sid, set_ids, nodes)` - adds (switches a group hop to sets).
  - `remove_onbridge_set(data, node_sid, set_id, nodes)` - the last set -> `LAST_SET` ("нельзя удалить последний
    набор: пул мостов был бы пуст - добавьте другой набор или переключите мост на группу 🌉 Bridge"); a pool
    that would be empty -> `LAST_SOURCE`.
  - `exclude_onbridge_bridge(data, node_sid, bridge, on=True, nodes)` - into / out of `pool_exclude`; an excluded
    `pref` stops being preferred; the last bridge -> `LAST_BRIDGE` ("нельзя исключить последний мост: пул мостов
    был бы пуст").
  - `drop_current_bridge(data, node_sid, nodes) -> (old, new)` - "удалить текущий мост": the current bridge goes
    to `pool_exclude` and the next takes the hop at once (re-include it with `exclude_onbridge_bridge(..., False)`).
  - `set_onbridge_pool(..., nodes=())` (pref / exclude, the old entry) recomputes the pool from the sets in the
    sets mode.
- Watcher (`mods/chains/chains_watcher.py`): nothing new in the main loop - a dead bridge -> the live pool member
  with the lowest ping (`_repick_hop1` over `pool_candidates`), a bridge that left the pool -> at once, none alive
  -> the node waits on the chain bridge (strict). Only the error of an empty pool says which source:
  "bridge1: нет живого моста - в наборах избранного нет годных мостов".

**Windows.**
- Mod chains, the hop 1 menu of a service chain (`ChainsConsole._bridge_menu`; no "служебная цепочка" caption on
  hop 1 any more, hop 2 is still locked): radio "🌉 Мосты группы Bridge" (`bridge_group`) / "⭐ Мосты из наборов
  избранного…" (`bridge_sets`: SetsChooser with the hop's sets checked; tooltips `bridge_mode_*_tip`), the caption
  "Наборы: A + B · N", "＋ Добавить наборы…" (`add_bridge_sets`), "－ Убрать набор ▸" (`remove_bridge_set`; the
  only set is gray "<name> - последний набор: пул был бы пуст"; no sets - the cascade is gray "Наборы
  избранного: только при источнике \"наборы\""), "🚫 Исключить мост ▸" (`exclude_bridge(cid, sid, True)`; the
  last pool bridge gray "<name> - последний мост пула"), "↩ Вернуть мост ▸" (`exclude_bridge(..., False)`), "🗑
  Удалить текущий мост (<name>)" (`drop_bridge`; gray "… - нельзя: это последний мост пула"). Exclude and drop ask
  the Watcher `check(cid)` (no back-off). "🔄 Автоподбор…" lists the source bridges (`onbridge_sources`); a
  manual "Заменить…" with a proxy not of the source is refused ("<name> - не из источника мостов звена"). Texts:
  `mods/chains/chains_texts.py` `bridge_*` (ru / en). Errors -> the status line ("Мост служебной цепочки: …"),
  the data go back.
- Host "🌉 Настройка bridge…" (`onbridge_dialog.OnBridgeDialog(..., sets=, on_source=, on_reopen=, on_drop=)`):
  "Мосты из: (•) 🌉 группы Bridge ( ) ⭐ наборов избранного", the favorites sets with a tick each
  (`gui._onbridge_sets`: id, name, n, checked, why = `sets_problem`), the bridge list = the source
  (`gui._onbridge_bridges` -> `onbridge_sources`), the old pool ticks / preferred radio / Save, and the button
  "Удалить текущий мост" (gray with "последний мост пула удалить нельзя"). A source change or a tick on a set in
  the sets mode is applied at once (`gui._onbridge_source` -> `set_onbridge_source`, saved + REFRESH) and the
  window opens anew; a refusal stays in the window (the warning line, the ticks go back): no set ticked ->
  "Отметьте ниже хотя бы один набор избранного", the last set -> `LAST_SET`. In the group mode a tick only
  prepares the choice. `gui._onbridge_drop_current` -> `drop_current_bridge`. i18n (ru / en): `onbridge_src_*`,
  `onbridge_sets_*`, `onbridge_set_row`, `onbridge_none_sets`, `onbridge_btn_drop`, `onbridge_drop_last`,
  `ctx_onbridge_unavailable`, `onbridge_openvpn`, `onbridge_auto_migrated`.

**Tests.** tests/test_onbridge_favorites.py (model: sources, exclusions, drop, last source, refresh stable, a
deleted set, SP geo, AmneziaWG / OpenVPN; host: every on path makes the chain and never the flag, OpenVPN gray +
IPC error, the start move once with a backup, the setup window source / sets / drop), tests/test_chains_mod.py
(`OnBridgeSetsWatcherTest`: an OpenVPN favorites bridge, a dead bridge -> the lowest ping, none alive -> waits, a
member leaving the set, the empty-pool error; `OnBridgeSetsConsoleTest`: the menu block and its gray reasons,
sets switch / add / remove, exclude / take back / drop with `check`, the auto dialog and a hand pick follow the
sets), tests/test_main_proxy_bridge.py (the old classic expectations now expect the service chain),
tests/test_profiles_dialogs.py (`test_openvpn_node_on_bridge_is_gray_with_the_reason`).

## Failover sub-chains (10.11.2026; updated 17-23.11.2026)
Decisions of the user 10.11.2026, SYSTEM_PROFILE_SPEC.md 15.8 C. A chain (service or ordinary) may have any number of
sub-chains (no hard cap since 17.11.2026, bounded only by free ports / bridges; `STANDARD_UNITS` 3 applies only to
"Стандартная отказоустойчивость"); a UNIT is the main one or a sub - the same hops except hop 1 (every unit its own
bridge), its own xray on its own STABLE internal ports. A FRONT xray holds the public ports and points at the active unit.

**Storage (settings.json "chains", only while the chain has subs; `chains_failover.py`, root, pure).**
- `"unit": {"id": "unit-1", "port": P, "bridge_port": B}` - the main unit (its bridge = `hops[0].ref`);
  `"subs": [{"id": "unit-<N>", "ref": "<bridge sid>", "port": P, "bridge_port": B, "hop": {...}}, ...]` (no count cap).
  `port` - the unit's internal chain port (CHAIN_PORTS; HTTP on port + 10000), `bridge_port` - its internal bridge
  port (BRIDGE_PORTS, node mode only, else 0); 0 - not allocated yet. The chain's own `port` / `bridge_port` stay
  the PUBLIC ports (the front's): clients and the node's `bridgeVia` never change.
- `normalize` -> `chains_failover.clean` after every chain (the public ports win): ids `unit-<N>` without repeats,
  subs with a ref, ports in range and not taken by a chain / another unit (else 0), subs only with a proxy as hop 1;
  no subs left - neither key; a broken value drops only "subs" / "unit" (never the chain).
  `allocate_port` / `allocate_bridge_port` never give a unit's internal port (`unit_ports`); `merge3` merges the
  "subs" list by id (`_by_id` takes `chain-` and `unit-`), so a role swap of the runner and a sub added in the window
  both survive.
- `units(chain)` -> `[{"id", "ref", "port", "bridge_port", "main"}]` (main first; [] without subs),
  `sub_problem(chain, nodes)` - why "＋ Сабцепочка" is not possible: no hops, hop 1 is an apps group, hop 1
  locked 🔒, reserved hops 2..N, OpenVPN; `add_sub` (its bridge: `free_bridge` - a pool bridge no other unit uses,
  running ones first; ValueError with the reason), `remove_sub` (the last one gone - both keys gone, a plain chain),
  `swap(chain, uid)` (the sub becomes the main one: refs and ports go with the units), `set_ref`, `bridge_pool`
  (pool_candidates of hop 1 without the refused: the dynamic bridge pool of a service chain, the favorites / own pool of
  an auto hop, else the hop's proxy), `allocate_unit_ports(data, cid, node_ports, is_free, node_mode)` (a stored port
  stays while nobody else has it), the health machine `UnitHealth` / `record` (`FAILS_TO_SWITCH` = 3 failures in a row
  spanning at least `FAIL_SPAN_S` = 20 s -> killswitch) / `lift` / `choose_active` (the active unit while it is not
  closed and not failed; else the eligible one with the lowest ping; None - block).

**Front and unit configs (`vless2socks/chain_front.py`, pure; the processes are `chain_runtime.ChainProcess`).**
- Front `build_front_config(port, units, active, api_port, bridge_port=None, bridge_dests=None)`: outbound `block`
  FIRST, per unit `<uid>.c` (socks -> 127.0.0.1:unit port) and in node mode `<uid>.b` (-> unit bridge port);
  inbounds `chain-in` (socks, UDP) / `chain-http` on the public port, `bridge-in` (socks, UDP) on the public bridge
  port, no sniffing anywhere; rules `chain-in` / `chain-http` -> balancer `bal-chain`, `bridge-in` -> the 15.7 lock
  (`_bridge_rules` with `balancerTag: bal-bridge` instead of the outbound, the rest -> block); balancers with
  `selector` = the active unit's tag (`block` when none; the exact tag, never a prefix - a prefix would spread the
  connections over every unit until the first override); `api: {"listen": "127.0.0.1:<api>", "services":
  ["RoutingService", "HandlerService"]}` (`API_SERVICES`). Runtime folder `<chain id>.front`.
- Units in the RUNNING front (C1-b, 10.11.2026): `add_unit(xray, api, uid, port, bridge_port, bridge, replace)` ->
  `xray api ado --server=127.0.0.1:<api> stdin:` with `{"outbounds": unit_outbounds(...)}` on stdin (`replace` -
  `rmo` of its old tags first: its ports changed); `remove_unit(xray, api, uid, bridge)` -> `xray api rmo
  --server=... <uid>.c [<uid>.b]`. Checked on xray 26.10.21 (`RealXrayTest`): `bo` takes an outbound added by `ado`
  at once although the selector does not name it; `bo` to a missing tag drops; after `rmo` of the selector's own tag
  the override still works; neither `ado` nor `rmo` (even of the outbound a connection runs through) breaks the
  running connections; `rmo` of a missing tag answers 0, `ado` of an existing tag 1.
- Switch: `switch(xray, api_port, active, bridge)` runs `xray api bo --server=127.0.0.1:<api> -b <bal> <target>`
  (`api_bo_args`; --server right after `bo`) for `bal-chain` (and `bal-bridge`); target `<uid>.c` / `<uid>.b` or
  `block`. Checked on xray 26.10.21 (tests/test_chains_failover.py `RealXrayTest`): new connections take the new unit
  at once, `block` gives blackhole. A failed override restarts the front with the new selector.
- Unit: `build_chain_config` of the unit's copy of the chain (port / bridge_port / hop 1 of the unit, no subs), then
  `unit_config(cfg, kill, probe_node)`: `kill` - the first rule sends `chain-in`, `chain-http` and every `bridge-in*`
  to `block` (added when missing; the default outbound stays `hop1`); node mode - the inbound `probe-node` (socks,
  no sniffing, ephemeral port) with the 15.7 lock to `hop<ni>` (the hop before the node): the end-to-end probe works
  while the unit is closed. Runtime folder `<chain id>.<unit id>` (`kill_orphans` takes it as any chain folder).

**Runner (`mods/chains/chains_units.py`, `Units`, one per Watcher: `Watcher.units`).**
- Watcher hooks: `_keep_up` after `_sync_pool` hands a chain with subs to `units.keep` (respecting the back-off;
  the plain process of the chain is stopped - the front takes the public ports) and asks the exit IP through the
  front (`units.exit_ip`, every EXIT_IP_EVERY); a chain whose last sub was removed goes back to the plain path
  (`units.stop`). `_stop_chain` (not kept, deleted, stopped by hand) and `stop_all` / `stop` stop the runner.
  `is_running` is true while the front runs; `check_hop` k >= 1 uses the probe ports of the active unit. `_save_data`
  and the runner's stores share `Watcher._save_lock` (load - merge3 - save).
- `keep` (every step, under the lock of the run, with the chain as stored NOW): the public port; node mode as the
  plain path (`_exit_node`: NODE_CHAIN_BRIDGE of the node to the PUBLIC bridge port, NODE_START; the node's link ->
  the 15.7 server); the unit ports (`allocate_unit_ports`, after the public ones, stored merged); the URLs of hops
  2..N (socket hops as the plain path); every unit started with its own bridge as hop 1 (a stopped bridge node gets
  NODE_START; a bridge that is not running / left the pool - killswitch + re-pick); the front - restarted only when
  its public ports or the node's server changed (or it is not running). A unit added / with new ports -> `add_unit`
  into the running front, a removed one -> `remove_unit` once it is not active (a removed active unit is switched
  away first): no restart, no connection breaks, no NODE_RESTART (`Units._sync_front`, injectable `handler`). An
  API failure -> logged ("api ado|rmo <uid> failed - the front restarts") and the front restarts with every unit as
  before. After a front (re)start in node mode a WireGuard / AmneziaWG node gets NODE_RESTART, a TCP node is only
  watched (11.11.2026, below).
- `tick` (thread `chains-units-<id>`, every TICK_S 2 s; idle_tick_s when steady; healthy units re-probed per
  `chains_speed_preset`, max = 10 s active / 10 s reserves): every due open unit probed in parallel (`PROBE_S` 6 s):
  node mode with a VLESS / SOCKS5 node - `bridge.measure_server` (TLS handshake / SOCKS5 greeting with the node's
  server) through the unit's `probe-node`; a WireGuard / AmneziaWG node - generate_204 through `probe-<ni>` (up to the
  hop before the node); an ordinary chain - generate_204 through `probe-N` (the last hop). `record`: `FAILS_TO_SWITCH`
  (3) failures in a row spanning at least `FAIL_SPAN_S` (20 s) - killswitch (draining `DRAIN_S` 120 s if its own bridge
  still answers and another unit is eligible; else repaired closed at once, its bridge marked bad for `BAD_S` 120 s)
  and a re-pick worker; `choose_active`: a change -> `switch` + `swap` stored (the new active one is the main one);
  none -> the front to `block` (the chain's error "все единицы лежат - killswitch цепочки, узел ждёт"; Main / Р1 / Р2
  also trigger `_donor_tick` after `DONOR_HOLD_S` 6 s). A switch never restarts the node and never changes its bridgeVia.
- Re-pick worker (thread `chains-repick-<id>-<uid>`, every REPICK_S 5 s until done): the running bridges of
  `bridge_pool` measured through THEIR OWN sockets (the handshake with the node's server, else generate_204), in
  the order: not marked bad, not used by another open unit, lowest ping; the best becomes the unit's bridge
  (`set_ref`, stored), the unit restarts CLOSED with it and its end-to-end probe must pass - only then `lift` and the
  unit restarts open (it may become active: a chain in block switches to it at once). Up to 3 candidates per try.
- WireGuard / AmneziaWG node after a switch: its UDP session to the old unit died with that unit's restart; the
  node is probed through its own socket for NODE_WATCH_S 12 s and gets NODE_RESTART only when it does not come back
  by itself (the open question of 15.8 C: no restart in the normal case).
- State (state.json, the window): the chain record gets `"units": [{"id", "ref", "main", "active", "ok", "ms",
  "kill", "error", "via", "running"}]`, `"active"`, and ok / ping_ms / via of the active unit (`running` = the front).

**Window (`mods/chains/chains_subs_ui.py` in `ChainsConsole._card` / `update_states`).**
- The bar of every card: "＋ Сабцепочка" (`sub_add`; gray with "＋ Сабцепочка - нельзя: <sub_problem>" in the
  tooltip, a click says it in the status line) -> `ChainsConsole.add_sub` (`chains_failover.add_sub`, commit,
  "Сабцепочка добавлена: мост <name>").
- Under the chain picture of a chain with subs: "Единицы отказоустойчивости" and one row per unit - "★ основная" /
  "сабцепочка N" (peach - the active one), "● работает" / "⛔ killswitch - подбирает мост" / "✕ не отвечает" /
  "… проверка", "мост: <name>", the ping, "✕" on a sub (`remove_sub`, asked: "Удалить сабцепочку N (мост …)…").
  The rows are redrawn in place on every probe (`UnitsPanel.update`). Texts `sub_*`, `unit_*`, `units_*` (ru / en).

**Not done / deviations from 15.8 C.**
- Adding / removing a sub no longer restarts the front nor the node (HandlerService `ado` / `rmo`, above); only
  when that API call fails the front restarts (NODE_RESTART only for a WireGuard / AmneziaWG node, 11.11.2026).
- In the sub-chains mode hops 2..N are fixed: no auto-pick / "fast" of hops 2..N (no candidates in the unit
  configs), "fast" of hop 1 is not used (the units pick their bridges), reserved hops are refused (`sub_problem`).
  A broken hop 2..N fails every unit unless that level carries parallel reserves (`@reserve` / `@reserve2` / reserve
  proxies) or, for Main / Р1 / Р2, an out-of-queue donor.
- The probe of a unit of a WireGuard / AmneziaWG node checks the way up to the hop before the node (generate_204);
  that the bridge carries the node's UDP is seen only by the node watch after a switch.

**Tests.** tests/test_chains_failover.py: the model (`ModelTest`: add up to 3 with different bridges, the refusals,
normalize / clean, remove / swap, ports, merge by unit id, the health machine), the configs (`FrontConfigTest`),
the runner with the Watcher and fakes (`RunnerTest`, `ThreadsTest`, `ServiceRunnerTest`: start, 2 failures ->
switch to the lowest ping + roles stored, killswitch lifted only after the end-to-end probe, all down -> block and
back, API failure -> front restart, add / remove sub through the API without a front restart or NODE_RESTART
(node mode too), a removed active unit switched away first, ado / rmo failure -> front restart, back to the plain
chain, manual stop, a bridge
leaving the pool, node mode with probe-node and the 15.7 lock, the WireGuard node watch), the window
(`UnitRowsTest`, `ConsoleSubsTest`) and the real xray (`RealXrayTest`, free ports of 127.0.0.1 only: switch and
killswitch; ado + bo to the new tag, rmo, a held connection that survives them, one front process all the way).

**Decisions of the user 10.11.2026 (after C).**
- Favorites sets of a service bridge all deleted: hop 1 keeps `"bridge_src": "sets"` with no sets and an empty
  pool (`chains_model.SETS_GONE`) - the node is without a bridge and waits; no fall back to the group 🌉 Bridge
  (`bridge_source` is "sets" whenever `bridge_src` is, `normalize` keeps it).
- Exclusive favorites bridges: `chains_model.favorites_bridge(chain)` (hop 1 auto from favorites - a service chain
  with "sets" or an ordinary auto hop 1 with "sets"), `bridge_holders(data, chain, nodes=...)` (hop 1 of every other
  chain and every failover sub, with "outranks": a holder not bound by the rule, else the earlier chain),
  `bridge_taken(data, chain, sid, nodes=...)` (`BRIDGE_TAKEN: <holder>`; a bridge the chain or one of its units has now
  yields only to a holder that outranks it). Two explicit exceptions: (1) `chains_model.shares_bridges` (On-Bridge of
  the `work_proxy` WireGuard node, 17.11.2026); (2) `chains_model.main_reserve_shared_vless_enabled()` (23.11.2026,
  default `true` — Главный узел and Р1/Р2 may co-hold VLESS bridges in `bridge_holders` and `BridgeClaims`, while
  non-VLESS protocols, ordinary chains and distinct units of the same chain stay strictly exclusive). Used by
  `pool_candidates` (index 0, with `data` and `nodes`), `_apply_bridges` (the window picks a free one), the Watcher
  (`_keep_up`: a taken current bridge -> repick now, none free -> the chain is stopped and waits), the units runner (a
  unit on a bridge of an earlier unit of the same chain or exclusively held by another chain -> killswitch and repick;
  repick never takes an exclusive bridge of another open unit) and `chains_failover.free_bridge` / `add_sub` (no free
  bridge -> ValueError, nothing changed).
- OpenVPN: `chains_failover.has_openvpn(chain, nodes)` (hop 2..N or the node is OpenVPN) -> `sub_problem` =
  `OPENVPN_NO_SUBS`; the Watcher never runs units for such a chain (plain path).
- NODE_LIST `server_key` (gui `_node_server_key` -> `chain_runtime.server_key`: sha1 of host:port, 12 hex, no
  secret) for I3 by server (`system_profiles.i3_conflict`, `server_twins`; SP_PIN reply `warning`).

**Per-unit hop 1, failover sets, standard failover (10.11.2026).** SYSTEM_PROFILE_SPEC.md 15.8 C10.
- Storage: a sub is `{"id", "ref", "port", "bridge_port", "hop"}`; `hop` - its OWN hop 1 (a chains_model hop,
  kind "proxy": sets, auto, pool, lock; a service chain - `pool_source` / `bridge_src` / `pool_exclude` / `pref`
  as its hops[0]); `ref` == `hop.ref` (`ref` wins when they differ). An old sub without `hop` reads a copy of
  hops[0] with its ref (`normalize` stores it). `chains_failover.clean` cleans `hop` with `_clean_hops` (no hop
  service id), `_normalize_sets` / `remove_set` / `sync_sets` treat sub hops as hop 1 of the chain; `merge3` merges
  them by key (subs by id). Hops 2..N stay common; fast / auto of hops 2..N still do not act (C2).
- API (`chains_failover`): `unit_hop(chain, uid)` (live dict: main - hops[0], sub - its `hop`; KeyError - no
  unit), `unit_chain(chain, uid)` (deep copy, hops[0] = the unit's hop 1, no "subs" / "unit"), `set_unit_hop(chain,
  uid, hop)` (cleaned; main keeps its hop id; ValueError), `bridge_pool(chain, nodes, apps_data, data, uid=None)`
  (pool_candidates of the unit's hop 1; a sub - and an auto main unit of a chain with subs - never takes a bridge
  from Russia / Belarus), `free_bridge` / `add_sub` (new sub: `new_unit_hop` - auto from the failover sets, a free
  bridge (B6 over every chain and unit), ValueError and nothing changed when none), `swap` moves hop 1 with the
  unit (hops[0] keeps its hop service id), `set_ref` writes the sub's `hop.ref` too.
  17.11.2026 (decision of the user): a new unit inherits the favorites sets of hop 1 of its chain
  (`chains_failover.unit_sets`): those first (only when hop 1 is a favorites hop - `chains_model.favorites_bridge`;
  known sets only), then the failover sets ("Bridge отказоустойчивости") as an addition, no repeats. A service chain
  (`chains_model.is_service`, e.g. On-Bridge) adds the failover sets whole; an ordinary chain adds only the failover
  sets of the types its own sets already have (a plain hop 1 never mixes types). Hop 1 without favorites sets - the
  failover sets only (as before). `new_unit_hop` builds the unit's auto hop 1 from that list.
- Failover sets ("Bridge отказоустойчивости"): data `"failover": {"sets": [...]}` beside "chains" / "sets";
  `chains_model.failover_sets(data)` (default `FAILOVER_DEFAULT_SETS` = `["all:amneziawg"]`), `set_failover_sets(data,
  ids)` (ValueError: empty, unknown set); unknown ids dropped by `normalize`, a removed set leaves them (none left -
  the default). `unit_bridge_unfit(node)` - "" or the reason (Russia / Belarus by flag / country, always).
- Standard failover: chain `"failover": "standard"`; `STANDARD`, `STANDARD_UNITS` 3, `is_standard`,
  `standard_problem` (sub_problem without the count), `apply_standard(data, chain, nodes, apps)` (adds subs up to 3
  units as `add_sub`, more stay; returns the added; ValueError - nothing changed), `clear_standard` (flag and every
  sub gone). `remove_sub` drops the flag (nothing is re-added); `normalize` keeps it only with >= 3 units.
- SystemProfile chains: `chains_model.is_system_profile_chain(chain, nodes)` (= `sp_chain` of the geo rule),
  `system_profile_chains(data, nodes)` (ids).
- Runner: `keep` / `repick` use `bridge_pool(..., uid=uid)` per unit; exclusivity per unit hop; the unit config's
  hop 1 is only kind / ref / type (its pool never restarts it). Tests: tests/test_chains_units_hop.py.

**Front target, `api bo`, NODE_RESTART, reasons in chains.log (11.11.2026).** `mods/chains/chains_units.py`,
`chains_watcher.py`, `vless2socks/chain_front.py`; tests/test_chains_reasons.py, tests/test_chains_downtime.py.
- Front target (fix A1): `_Run.front_target` - what the RUNNING front routes to (`None` - block, `NO_FRONT` - never
  started); set by a front start and by a passed `api bo` only. `_choose` switches when the wanted unit differs from
  `active` OR from `front_target` (`_routed`). `keep` picks the main unit only at the very first start (no front
  yet) - it no longer resets `active` of a chain in block, and keeps the block error (`BLOCK_ERROR`) while the front
  routes to block. Was: every keep (~20-36 s) set `active` to the main unit while the front stayed in block; a
  re-pick that lifted that unit before the next tick never sent `api bo` - state OK, all traffic dropped, and
  "switch unit-N -> block" repeated every keep.
- `api bo` (fix A2): sent only when `front_target` differs from the wanted target; a failure is tried again
  (`API_RETRY_S` 0.5 s, 1.5 s - 3 tries) before the front restarts. `chain_front.last_error()` (per thread) gives
  the rc / stderr / timeout of the last failed `bo` / `ado` / `rmo`; it goes to the log and to the restart reason.
  Was (13:58 11.11.2026): one try under the load of 243 xray starts failed, every front restarted, every exit node
  got NODE_RESTART - twice in 25 s.
- A unit whose bridge still answers fails while no other unit works: it stays active without touching the front
  (no `api bo` to block and back).
- NODE_RESTART after a front (re)start in node mode (decision 11.11.2026): needed only for a WireGuard /
  AmneziaWG node (`UDP_NODES`) - its UDP session dies with the old front and does not come back by itself (live
  08.11.2026, the reason of the rule of the plain path). A TCP node (VLESS / SOCKS5 - the exit nodes of the
  SystemProfiles are SOCKS5) is NOT restarted: the front comes back on the same public bridge port and the node's
  next connections dial it again; a restart only cut the profile's live connections once more. Such a node is
  watched instead (`node_watch`, NODE_WATCH_S 12 s): NODE_RESTART only when it does not answer through its own
  socket while the chain works. Never while the front routes to block (the node cannot answer then): a WireGuard
  node's restart is deferred (`node_pending`) and done once when the front leaves block; the watch counts only while
  the active unit works. The plain path (a chain without subs) keeps NODE_RESTART after every chain restart.
- Every outage / restart line of chains.log carries `reason=<code>` and the data (transitions only, never every
  probe). Codes: `e2e_timeout` (the end-to-end probe got no answer in PROBE_S), `e2e_fail` (it failed at once:
  refused / reset), `port_closed` (the unit's probe port does not listen), `bridge_dead` (hop 1 of the unit does
  not answer its own probe either), `bridge_gone` (the bridge left the pool / not running), `proc_exit` (an xray
  exited, its code), `sig_changed` (the config changed - the changed fields are named), `killswitch` / `lift`
  (a unit restarted closed / open), `api_failed` (the front API, rc / stderr), `pool_silent` (no pool candidate
  answered, N/M), `pool_empty`, `warmup`, `repick`, `drain`, `manual`, `start`, `node_watch`; the plain path:
  `autopick`, `fast`, `check_failed`. A killswitch says bridge alive vs. dead (its hop-1 probe), fails N/3 and the
  last OK time; NODE_RESTART names the chain, the reason and the SystemProfiles it cuts (`system_profiles.json`
  "pinned_port" -> "logical", `chains_units.profiles_of_port`). Examples:

      chain-14: unit-1 failed 3 probes - killswitch; reason=bridge_dead: bridge (hop 1, Proxy-1 :1262) dead - its own probe failed too; end-to-end probe: no answer in 6 s (timeout); fails 3/3, last OK 13:57:10
      chain-14: unit-1 failed 3 probes - killswitch; reason=e2e_timeout: bridge alive (hop 1, Proxy-1 :1262, 50 ms), path past it dead - end-to-end probe: no answer in 6 s (timeout); fails 3/3, last OK 13:57:10
      chain-14: unit-1 killswitch -> draining 120 s (its bridge answers): live connections finish, new ones go to unit-2, then repaired; reason=e2e_timeout
      chain-14: switch unit-1 -> unit-2, downtime 4.5 s (no traffic since 13:57:12); reason=e2e_timeout: unit-1 out: bridge alive (...)
      chain-14: unit-1 repick: pool silent: 0/3 candidates answered (Proxy-1, Proxy-2, Proxy-3); reason=pool_silent
      chain-14: unit-1: bridge Proxy-2 works (60 ms) - killswitch lifted; reason=repick: Proxy-1 -> Proxy-2 (Proxy-1 dropped: bridge (...) dead ...); 1/3 pool candidates answered
      chain-14: api bo did not answer - the front restarts; reason=api_failed: api bo -> block failed 3 tries, last: bal-chain -> block: rc=1, stderr: ...
      chain-14: front on :1902, bridge :2002 -> block; reason=api_failed: ...
      chain-14: NODE_RESTART Proxy-240 deferred: the front routes to block - once it leaves block; affects profile 6 (:1340)
      chain-14: node Proxy-243 :1313 (socks5, TCP) not restarted after the front restart: its next connections dial the same bridge :2002; watched 12 s, NODE_RESTART only if it does not answer
      chain-14: unit-2 started via :1316 on :1914, bridge :2013; reason=sig_changed: config changed: hop 1: ref; via 1310 -> 1316
      chain-8: started via :1161 on :1905, node hop 2 :1030, bridge :2005; reason=fast: hop 1 Proxy-11 -> Proxy-12 (240 ms -> 90 ms)
      chain-8: NODE_RESTART Proxy-7 :1030 (the chain restarted (reason=fast: ...)); affects no system profile (:1030): ok

- Downtime: the switch of a chain from a failed unit to a working one (and block -> unit) carries `downtime <t> (no
  traffic since HH:MM:SS)`, counted from the FIRST failed probe of the active unit (a probe that passes again
  before the switch cancels it - a blip; a warm-up failure does not start it) or from the switch to block;
  `ok: False -> True` of a chain carries the time since its `ok: True -> False`. Format `12.3 s` / `2 min 08 s`
  (`fmt_downtime`), monotonic clock. Accuracy: the start is when the failed probe ENDED (up to PROBE_S 6 s after
  the traffic really stopped) on a tick grid of TICK_S 2 s, so the real outage is longer by up to ~PROBE_S +
  TICK_S; the `ok` downtime follows the state updates (the Watcher step, 20 s) - a rough figure.

## System TUN / главный узел (decision of the user 16.11.2026; build/system_tun_brief.md)
- Setting: settings.json `"system_tun": {"enabled": false, "port": 1888, "tun_name": "v2s-system"}`
  (`settings_manager.get_system_tun` / `normalize_system_tun` / `set_system_tun`; off by default). `port` 1024–55535
  (the front also serves HTTP on port + 10000); `tun_name` - latin, digits, `-_.`, up to 32.
- Port reserve: `settings_manager.reserved_service_ports()` = {port, port + 10000} - whether the option is on or off.
  Skipped by `subscriptions.allocate_ports` (new proxies), `gui.find_free_port`, `chains_model.allocate_port` /
  `allocate_bridge_port` (`chains_model.reserved_ports`), `chains_failover.allocate_unit_ports`. A new port is checked
  by `settings_manager.system_tun_port_problem(port, node_ports=, chains=, is_free=, current=)`: the range,
  TelegramProxy, System / Work Proxy, every proxy (SOCKS and +10000), every chain front / bridge port, free now.
- The main node = the chain `"service": "system_tun"` in settings "chains" (`chains_model.is_system_tun`,
  `system_tun_chain`). Exactly one; `normalize` keeps the first one, puts it FIRST in "chains" (the Tk window and the
  web UI list it first) and keeps its port (any 1..55535, not CHAIN_PORTS; another chain on that port loses its
  port). Made by the host (`ensure_system_tun_chain(data, nodes, port, enabled, create)`) once the direct set (below)
  has a proxy: name "Главный узел", hop 1 = a member of the set (a running one first) with `"auto": true` and
  `"sets": [<the direct set id>]` - the DEFAULT (a hop 1 with no sets is bound to it; while on it a current proxy
  that is not a member is replaced, 🔒 does not hold it). Favorites sets the USER chose for hop 1 (any set, also
  `all:vless`; `chains_model.main_hop1_user_sets(data, chain)`) are kept - never rebound to the direct set on a
  refresh / restart / migration (decision of the user 17.11.2026); the auto-pick, the failover and the "⏭ next from
  the favorites" button walk them. Refined 17.11.2026 (decision of the user): "never rebound" is about the stored
  hop; when EVERY proxy of the user's sets is dead, the Watcher rides a member of the direct set meanwhile
  (`chains_watcher._fallback_via`: the current fallback first, the running members probed in parallel - lowest ping,
  the stopped ones started on demand; members of the hop's own pool skipped). The fallback lives in memory only -
  the ref in settings.json stays the user's, the chain state `via` = the fallback port, its `error` says
  `main_fallback` (chains_texts, ru / en, with `"ok": true`); the user's sets are tried again every
  `FALLBACK_RECHECK_S` (120 s) and taken back on the first live answer; a fallback the check finds dead (bridge1)
  is marked bad for `BAD_BRIDGE_S` and the next one is taken at once (`_force`). With user sets
  `system_tun_direct_sids` adds the members of the direct set too (the fallback also goes out directly). Never removed
  (`remove_chain` -> False; the window says `SYSTEM_TUN_LOCKED`), switched off -> kept, not run. Otherwise an
  ordinary chain: hops 2..N may be added, 🔒 / fast work as everywhere (it is NOT `is_service`).
- The direct set "Главный узел - прямые" (16.11.2026; the first scheme "hop 1 = Все VLESS" is gone: with it every
  VLESS proxy went out directly and the ones the provider cuts never came up). A favorites set of settings "chains"
  "sets" with `"service": "system_tun_direct"` (`chains_model.SERVICE_DIRECT_SET`), type VLESS, plus `"auto":
  [sid, ...]` - the members the probe added; a member that is not in "auto" is MANUAL (added by hand - in the
  favorites window, the web UI, `direct_set_add`). Exactly one (`normalize` keeps "service" / "auto" of the first),
  never removed (`remove_set` -> ValueError `DIRECT_SET_LOCKED`), its type cannot be changed. API:
  `direct_set(data)`, `ensure_direct_set(data) -> (set, made)` (17.11.2026: a VLESS set named
  `DIRECT_SET_NAME` that lost its service mark gets it back with `"auto": []` - no twin "... 2"; made = True then),
  `direct_set_sids(data, nodes=())`,
  `direct_set_mode(data, sid) -> "auto" | "manual" | ""`, `direct_set_add(data, sid, nodes=())`,
  `direct_set_remove(data, sid) -> bool`, `direct_probe_candidates(nodes)` (every VLESS proxy),
  `apply_direct_probe(data, {sid: bool}, nodes) -> {"added", "removed", "alive", "outage", "changed"}` (alive -> joins
  as auto; a failed AUTO member leaves; a manual member stays whatever the result; a member that is no longer a VLESS
  proxy leaves; NOT ONE proxy alive = no network: nothing is removed), `system_tun_problem(data, nodes) -> ""` |
  `NO_DIRECT` "нет узлов, работающих напрямую" | "главный узел ещё не создан" (the set has a proxy, the chain is not
  made yet), `direct_set_view(data, nodes, servers, probe)` (the rows with
  mode / the last probe + "alive", "problem", "warning" `DIRECT_FEW` when fewer than 2 are alive).
- The probe (`vless2socks/direct_probe.py`): `probe_nodes(nodes=[{"sid", "url"}], prober=, timeout=8) -> {sid: {"ok",
  "ms", "error"}}`; the default prober `XrayDirectProber` starts temporary `bin\xray-direct.exe` processes (32
  proxies each, up to 4 at once; one local SOCKS inbound per proxy on a free port, the outbound with sendThrough =
  the physical IP, the environment without *_PROXY, the config file with the keys is deleted) and asks
  `https://www.google.com/generate_204` through every inbound in plain Python (SOCKS5 + TLS, no curl), 8 s per
  proxy; a prober is replaceable (the tests run no xray). `Controller` (one per host: `direct_probe.controller()`):
  `due()` -> "first" (never probed) | "period" (every 30 min; every 5 min while nothing was alive) | "network"
  (another physical IP or default gateway - `network_signature()`, looked at in a background thread every 30 s) |
  "manual" (`ask()` in the host, `request_refresh()` from any process = the flag file
  `runtime/system_tun_direct.request`) | ""; `start(nodes, reason, done)` - one run at a time in a background
  thread; the last result - `runtime/system_tun_direct.json` (`load_state`: "at", "reason", "net", "results": {sid:
  {"ok", "ms", "error", "at"}}, "asked", "alive", "error"; no secrets).
- Kept up exactly while `system_tun.enabled` AND the direct set has a proxy (`chains_model.needed` ignores its
  "auto"; with hop 1 on the user's sets - while hop 1 has a proxy). The Watcher syncs its port and hop 1 with the
  setting / the set every step
  (`ensure_system_tun_chain(..., create=False)`; never makes the chain or the set - one writer); hop 1 is
  auto-picked as any auto hop (from its sets), and a hop-1 proxy that answers locally but not further is
  replaced at once (`_rotate_bridge`, marked bad BAD_BRIDGE_S).
- Bindings (`vless2socks/xray/config_builder.apply_system_tun` / `system_tun_mode`, applied by
  `gui.ProxyInstance._runtime_cfg`): option on - every node gets `sendThrough: "none"` (its traffic goes into the
  system TUN -> the main node) except the direct ones: hop 1 of the main node (`chains_model.system_tun_direct_sids`:
  hop 1 ref + its pool - on the direct set only its members; on the user's sets EVERY candidate, since hop 1 of the
  main node through the TUN would loop into the main node itself; hop 1 of failover subs, socket hops), the nodes / chains with `tun_bypass` - `"auto"` = the physical IP, never into their own TUN - and the
  nodes with an explicit sendThrough (never touched). A VLESS proxy that is NOT in the set is an ordinary node:
  `bin\xray.exe`, no binding, through the TUN. AmneziaWG / OpenVPN / On-Bridge nodes are not rebound.
  `chain_runtime` needs no change: the chain xray dials only 127.0.0.1 or through dialerProxy.
- An EMPTY direct set (no probe yet, nothing works directly, the user emptied it): no chain is made / it is not
  kept up, the TUN is NOT started (a running one is stopped), every node keeps the binding of the option OFF,
  runtime/system_tun.json says `"enabled": false`; the status is `NO_DIRECT` (host log, `settings.system_tun_get`
  "problem"). Fewer than 2 alive members - the warning `DIRECT_FEW`.
- Host (`gui.VlessApp._system_tun_tick`, every 4 s): makes the direct set and the chain, starts the direct probe
  when `Controller.due()` says so (`_system_tun_probe_tick` - never blocks the UI thread; the result is applied on
  the GUI thread by `_system_tun_probe_done`: `apply_direct_probe` + `ensure_system_tun_chain` + REFRESH to the
  mods; `system_tun_reprobe()` - "probe now"), restarts every running node whose binding
  changed (at most once per 60 s per node), starts / stops / restarts the TUN (`vless2socks.system_tun`: spec with
  `direct_programs=[]` - bin\xray.exe / bin\mihomo.exe run every node - and `direct_domains` = the hosts of the pool;
  restart on a new port / adapter name, again after 60 s when it went down), writes `runtime/system_tun.json`
  (`chains_model.leakguard_state` -> `system_tun.write_leakguard_state`: on a change of hop 1 / pool / setting and
  every 300 s), stops the TUN on exit. While on, the app-TUN (v2s-apps) leaves through `tun_name`: `get_setting(
  "app_tun_vpn_clients")` adds the client "vless2socks System TUN" (priority 1).
- The TUN supervisor of the host (`_system_tun_supervise`, 16.11.2026):
  - Start limit. A start = a UAC prompt, so after `start()` == True the host waits for the adapter
    (`system_tun.wait_started()`, in the background thread). A failure = `start()` returned False or the final state
    is "stopped". `SYSTEM_TUN_START_TRIES` = 2 failures in a row (the second one after `SYSTEM_TUN_RETRY_S` = 60 s):
    `app._system_tun_start_blocked` = the error text, ONE log line, no more starts (the status is still looked at
    every 60 s). The count and the block are dropped by: a change of what the user set (the option - `enabled` or
    `wanted`, `port`, `tun_name`), `gui.VlessApp.system_tun_retry()` (public, GUI thread; the next tick starts the
    TUN; True - the option is on), the state "running". `_system_tun_epoch` - a start that was still running when
    the block was dropped is not counted. Also on `gui.VlessApp` (25.11.2026): `clear_node_tun_bypass(sids) ->
    list[str]` (clears per-node `tun_bypass` flags and saves) and `system_tun_force_rebind(sids=None) -> int`
    (resets per-node `_system_tun_restart_at` rebind cooldowns for immediate rebinding).
  - Addresses. `_system_tun_state` takes name -> [IPv4] of every server from the state it writes to
    runtime/system_tun.json (pool / direct / probe / current: `_system_tun_take_ips` -> `app._system_tun_ips`, a new
    dict every time; a name with no address in a new answer keeps the addresses known before; a name that is an IP
    is left out). `_system_tun_spec` passes the names of the direct nodes as `direct_domains` and those with known
    addresses as `direct_hosts` -> the top-level `hosts` of the mihomo config: under the strict firewall of
    LeakGuard (StrictFirewall) mihomo.exe has no rule for DoH directly, so the server names of the direct nodes
    are answered from `hosts` with no network; DoH directly (`nameserver-policy`) stays only for the names without
    an address. An old module without the field `direct_hosts` gets the spec without it.
  - First start: not before the address of the hop 1 server of the main node is known, but the wait is at most
    `SYSTEM_TUN_IPS_WAIT_S` = 20 s (then the TUN starts without it, one log line); waiting is not an attempt.
  - Reload. The TUN runs and the names / addresses changed: `system_tun.reload(spec)` in a background thread - the
    config goes to the running mihomo over its external-controller (127.0.0.1, a random port and secret chosen
    by `start()`, kept in runtime/system-tun/spec.json; the secret is never logged), the adapter is not re-created,
    no UAC. At most once per `SYSTEM_TUN_RELOAD_GAP_S` = 30 s; False (another socks_port / tun_name / egress, the
    controller refused, a TUN started without the controller) is NEVER a reason to stop or start the TUN: one log
    line, the next try not before `SYSTEM_TUN_RELOAD_RETRY_S` = 300 s.
  - The address of the TUN adapter comes from `dns.fake-ip-range` of the config (`system_tun.TUN_FAKE_RANGE` =
    198.19.0.1/16; mihomo 1.19.33 does not read the key `tun.inet4-address`; the default 198.18.0.1/30 belongs to
    the app-TUN v2s-apps). DNS mode is redir-host - the range is not used for fake-ip.
- Window: the card of the main node carries «Главный узел · TUN · :<port>» (`chains_texts` `system_tun*`); VIEW / VIEWS
  give `"system_tun": true, "system_tun_label"`. Its bar has "⟳ прямые" (`ChainsConsole.refresh_direct` ->
  `direct_probe.request_refresh()`: the host probes at its next tick and REFRESH brings the new set; the tooltip
  `direct_tip` - the size of the set, manual ones, the last probe); the set itself is edited in "★ Управление
  избранным" like any set (a proxy put in there is a manual member).
- Web (host_web/settings.py, the ops of the WEB command): `settings.system_tun_get` -> {enabled, port, tun_name,
  port_min, port_max, chain, current: {sid, name, running} | null, state: off | on | problem | probing, problem,
  warning, direct_set: the facade view `system_tun_direct.view` (below): {nodes: [{sid, name, host, port, mode, ok,
  ms, checked}], probing, checked, alive, warning, error}, candidates: [{sid, name, host, port}] (the VLESS proxies
  outside the set)}; every op has the signature (app, args); `settings.system_tun_set`
  {values: {enabled?, port?, tun_name?}} (the port - `system_tun_port_problem` + free now: code "conflict"; a bad
  value: "bad_args"; then `ensure_system_tun_chain` and a host tick); `settings.system_tun_direct_refresh` (the
  probe starts now, also while the option is off; reply + "started"); `settings.system_tun_direct_add` /
  `settings.system_tun_direct_remove` {sid} (add: the proxy becomes a MANUAL member, an auto one too; remove: takes ANY member out - a
  manual or an auto one; "not_found" when the proxy does not exist / is not a member); `settings.system_tun_bypass`
  {chain, on} (`set_tun_bypass`); `settings.system_tun_retry` `{enable?, clear_node_bypass?, force_tick?, urgent_sids?}`
  (25.11.2026: optionally enables `system_tun`, clears per-node `tun_bypass` via `clear_node_tun_bypass`, resets
  `_system_tun_tries` / `_system_tun_start_blocked` via `system_tun_retry`, resets rebind cooldown via
  `system_tun_force_rebind`, and schedules an immediate `_system_tun_tick()`). Every reply is the snapshot of
  `settings.system_tun_get`; `settings.get` has "system_tun": {enabled, port, tun_name}. No links or keys in any of them.
- The facade of the direct set for host_web / Tk: the module `system_tun_direct.py` (project root; called on the Tk
  thread, nothing blocks - the probe runs in the background; `app` = gui.VlessApp or a fake with `instances`):
  `view(app)` -> {"nodes": [{"sid", "name", "host", "port", "mode": "auto" | "manual", "ok": true | false | null,
  "ms": int | null, "checked": ISO 8601 | null}] (the set in its order; null - the proxy was not probed yet),
  "probing": bool, "checked": ISO 8601 | null (the last finished probe), "alive": int (members that passed the last
  probe), "warning": "" | `DIRECT_FEW` (the set is not empty and fewer than 2 are alive; not probed yet counts as
  alive), "error": "" | `NO_DIRECT` (an empty set) | the error of the last probe}; `refresh(app)` (starts the probe,
  also while the option is off; a running one is not doubled; the view with "probing": true), `add(app, sid)`
  (manual; ValueError - no such proxy / not VLESS; saves, REFRESH to the mods, a host tick), `remove(app, sid)`
  (a manual or an auto member; KeyError - not a member; a removed auto member comes back with the next probe when
  alive), `candidates(app)` -> [{"sid", "name", "host", "port", ...}] (the VLESS proxies outside the set).
- REST of the web UI (webui_proto): `GET /api/settings/system_tun` (carries `direct_set` - the facade view - and
  `direct_candidates`), `POST /api/settings/system_tun/direct/refresh`, `POST /api/settings/system_tun/direct`
  {sid}, `DELETE /api/settings/system_tun/direct/{sid}`; each returns the same snapshot.
- «Напрямую, мимо TUN» (addendum 16.11.2026): a node flag instances.json `"tun_bypass": true` (Overview context menu
  «↗ Напрямую, мимо TUN», badge ↗; `ProxyInstance.set_tun_bypass`) and a chain flag settings "chains" `"tun_bypass":
  true` (`chains_model.tun_bypass` / `set_tun_bypass`; the window: «↗ мимо TUN» in the card bar; VIEW `tun_bypass`;
  the main node - always). `chains_model.tun_direct_plan(data, nodes, node_flags)` -> {sid: [(main|node|chain, id)]}
  - the hops of the main node, the flagged nodes, every proxy hop / pool / hop-1 bridge of a flagged chain. While the
  option is on such nodes run `bin\xray-direct.exe` (`config_builder.ensure_direct_xray`: a copy of the xray found,
  size + SHA256, re-checked whenever either file changed - after tools/get_xray / the updater too; `apply_system_tun`
  puts it into `xrayPath` unless the node has its own) with sendThrough auto (the physical IP); all others -
  `bin\xray.exe` with no binding; off - the flags are ignored. A change of a flag / the option restarts the affected
  running nodes (the mode compare in `_system_tun_tick`, `effective_send_through`: none / direct / auto / explicit).
  runtime/system_tun.json gets `"direct_xray"` and `"direct": [{"kind", "id", "name", "socket", "sid", "host", "port",
  "ips"}]` (one row per proxy and reason; `socket` - the node port, of a chain - its front); "pool" and
  `direct[kind=main]` = the members of the direct set (not every VLESS). It also gets `"probe": [{"sid", "host",
  "port", "ips": [...]}]` - every candidate of the direct probe (all VLESS proxies, `direct_probe_candidates`):
  LeakGuard allows `xray-direct.exe` the addresses of direct[] + pool / current + probe[] (otherwise under
  StrictFirewall the probe cannot find new direct proxies); `bin\xray.exe` still gets no direct rule.
- «Through Главный TUN» & «Параллельный Главный узел» on level 1 for any chain (25.11.2026):
  - Chain header carries two toggles for every chain except the Main Node, always visible even while System TUN is
    off (replacing the old header pair «Прямой режим» + «Главный ∥ мост»; the `⋯` menu still keeps
    `↗ Напрямую, мимо TUN` / `tun_bypass`).
  - **«Through Главный TUN»** (`through_main`): sequential routing where the Main Node is the first link before hop 1
    (`ПК -> [TUN Главный узел] -> звено 1 -> ...`). Model: `chains_model.through_main_blockers(...)` returns the list
    of blockers (`systun_off`, `tun_stopped`, `parallel_main_on`, `tun_bypass_on`, `node_tun_bypass`, `main_conflict`,
    `awg_bound`, `explicit_send_through`, `reserve_cycle` with `fixable: bool`); `chains_model.set_through_main(data,
    cid, on, default=None, ensure_auto=True)` switches sequential mode (on=True: refuses Main Node / reserve cycles,
    explicitly sets `parallel_main=False` to beat `parallel_main_default`, clears `tun_bypass`, sets `auto=True`;
    on=False: sets `tun_bypass=True`). Enabling automates the whole path: enables `system_tun` if off, clears
    `parallel_main` and `tun_bypass`, sets `auto=True`, clears per-node `tun_bypass` on entry proxy(ies) via
    `gui.VlessApp.clear_node_tun_bypass`, calls host IPC `settings.system_tun_retry` (resets `_system_tun_tries` /
    `_system_tun_start_blocked`, resets rebind cooldown via `system_tun_force_rebind`, triggers immediate
    `_system_tun_tick()`), and starts/restarts the Main Node and target chain in the Chains mod.
  - **«Параллельный Главный узел»** (`parallel_main`): runs the Main Node in parallel on level 1 (hop 1) of **ANY**
    chain (not restricted to On-Bridge / exit-node chains; the old «нет конечного узла» refusal is removed).
    - Node-mode / On-Bridge chains keep `vless2socks/chain_front.py` (`bal-bridge` `roundRobin` over `via-main` +
      `par-<active_unit>`, `burstObservatory`).
    - Ordinary chains (1-hop or multi-hop, with or without sub-chains): `chains_watcher.parallel_members` prepends
      runtime-only `chains_model.MAIN_PARALLEL_ID = "@main"` (`socket:<system_tun_port>`, never stored in
      `hop.parallel`, not counted toward `MAX_PARALLEL=3`) on level 0 (`i == 0`); `chain_runtime._add_levels` builds
      step 0 (`lvl-1`) as `roundRobin` over `["hop1p0", "hop1p1"]` with `fallbackTag` to reserves `lvl-1-2..m` (or
      `hop1p0`). The chain's own hop-1 proxy stays direct (`tun_bypass=True`) so it does not loop through the TUN.
      Toggling ON also auto-enables `system_tun`, retries a stopped TUN, and starts the chain.
