# Mods for vless2socks — contract v1 (stages 1-2)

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
