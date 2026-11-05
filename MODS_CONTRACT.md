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
