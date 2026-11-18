"""Test package guard: tests can never modify the user's real data.

Two layers:
1. Isolation by default: on import, the app modules' data paths (settings, instances,
   config, .env, backup folder) point into a temp folder for the whole test run.
   Tests that set their own temp paths keep working; restoring "the original" value
   restores the temp one.
2. A backstop audit hook (below).

The app's modules default to the real files next to gui.py (settings, instances, the
backup password in .env, encrypted backups) and to the real launcher folder. A test that
forgets to redirect one of them used to overwrite the user's data. This audit hook turns
any such write, delete or rename into a PermissionError, so the test fails instead.
"""

import os
import sys

_APP_DIR = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PROTECTED_NAMES = {"settings.json", "instances.json", "config.json", ".env", ".vless2socks.lock",
                    "claude_accounts.json", "ip_history.json", "ip_history.json.tmp", "system_profiles.json"}
_PROTECTED_DIRS = [os.path.normcase(p) for p in (
    r"C:\MyFiles\Proxy", os.path.join(os.path.expanduser("~"), "Documents", "VlessBackups"),
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "proxys"),
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs"),
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runtime", "mods"),   # mod caches (runtime\ itself: temp xray/awg configs)
    r"C:\MyFiles\herdrCenter")]
# the real app's ports: the GUI IPC server and the profiles mod's control port (MODS_CONTRACT.md) -
# a test never talks to the running app or its mods
REAL_PORTS = frozenset({10196, 10197, 10198, 10199})   # + mods "apps" (mods/apps) and "chains" (mods/chains)


def _private_ports() -> None:
    """The test run and every process it starts get free ports of their own (V2S_IPC_PORT, V2S_MOD_PORT_*), set before
    any app module is imported: a call a test forgot to fake finds nothing instead of the running app."""
    import socket
    for var in ("V2S_IPC_PORT", "V2S_MOD_PORT_PROFILES", "V2S_MOD_PORT_APPS", "V2S_MOD_PORT_CHAINS"):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            os.environ[var] = str(s.getsockname()[1])


_private_ports()


def _one_dpi_mode() -> None:
    """Per-monitor DPI for every run. Some test modules set it on import, and it holds for the whole process: without
    this a test sees one scale alone and another in the full run (at 200% its pixels are half as wide)."""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


_one_dpi_mode()


def _private_clipboard() -> None:
    """The clipboard of a test run lives in memory: the real one is the user's, and a test that copies something would
    silently replace what the user has copied. Tests that need more mock these methods on top of this."""
    import tkinter as tk
    memory = {"text": ""}
    selection_get = tk.Misc.selection_get

    def read():
        if not memory["text"]:
            raise tk.TclError('CLIPBOARD selection doesn\'t exist or form "STRING" not defined')
        return memory["text"]

    def clear(self, **kw):
        memory["text"] = ""

    def append(self, string, **kw):
        memory["text"] += str(string)

    def get_selection(self, **kw):
        return read() if kw.get("selection") == "CLIPBOARD" else selection_get(self, **kw)

    tk.Misc.clipboard_clear = clear
    tk.Misc.clipboard_append = append
    tk.Misc.clipboard_get = lambda self, **kw: read()
    tk.Misc.selection_get = get_selection


_private_clipboard()
_WRITE_EVENTS = {"os.remove", "os.rename", "os.replace", "os.rmdir", "shutil.rmtree", "os.truncate",
                 "shutil.copyfile", "shutil.move"}


def is_protected(path) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(os.fspath(path)))
    except (TypeError, ValueError):
        return False
    folder, name = os.path.split(p)
    if folder == _APP_DIR and (name in _PROTECTED_NAMES or name.startswith(".instance_")
                               or name.endswith(".hbak")):
        return True
    if folder == os.path.join(_APP_DIR, "instances") and name.startswith(".instance_"):
        return True
    return any(p == d or p.startswith(d + os.sep) for d in _PROTECTED_DIRS)


def _guard(event, args):
    if event == "open":
        if not args or isinstance(args[0], int):
            return
        mode = args[1] if len(args) > 1 else "r"
        flags = args[2] if len(args) > 2 else 0
        writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
            isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC))
        if writing and is_protected(args[0]):
            raise PermissionError(f"test tried to write the user's real file: {args[0]}")
    elif event in _WRITE_EVENTS:
        targets = args[:2] if event in ("os.rename", "os.replace", "shutil.copyfile", "shutil.move") else args[:1]
        if event in ("shutil.copyfile", "shutil.move"):
            targets = args[1:2]                       # the source may be a real file; the target may not
        for target in targets:
            if target is not None and not isinstance(target, int) and is_protected(target):
                raise PermissionError(f"test tried to {event} the user's real file: {target}")


if not getattr(sys, "_vless2socks_test_guard", False):
    sys.addaudithook(_guard)
    sys._vless2socks_test_guard = True


def _isolate_data_files() -> None:
    import atexit
    import shutil
    import tempfile
    from pathlib import Path

    app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    profiles_mod = os.path.join(app_dir, "mods", "profiles")    # mod "profiles": `import profiles_console`
    if profiles_mod not in sys.path:
        sys.path.append(profiles_mod)
    apps_mod = os.path.join(app_dir, "mods", "apps")            # mod "apps": `import apps_console`
    if apps_mod not in sys.path:
        sys.path.append(apps_mod)
    chains_mod = os.path.join(app_dir, "mods", "chains")        # mod "chains": `import chains_console`
    if chains_mod not in sys.path:
        sys.path.append(chains_mod)
    tmp = Path(tempfile.mkdtemp(prefix="v2s_tests_data_"))
    atexit.register(shutil.rmtree, tmp, True)
    (tmp / "backups").mkdir()

    import settings_manager
    settings_manager.SETTINGS_FILE = tmp / "settings.json"
    settings_manager.DEFAULT_BACKUP_DIR = str(tmp / "backups")
    try:
        settings_manager.DEFAULT_SETTINGS["backup_dir"] = str(tmp / "backups")
    except Exception:
        pass
    try:                                  # SPEC main 15: settings "webui_default" (real default True) opens the web
        from host_web import launch as _web_launch      # view; GUI tests keep the Tk paths - a test of the web branch
        _web_launch._real_wants_web = _web_launch.wants_web     # patches launch.wants_web, its own test uses
        _web_launch.wants_web = (lambda get=None:                # _real_wants_web. And no test ever starts a real
                                 False if get is None else _web_launch._real_wants_web(get))   # web window:
        _web_launch.POPEN = lambda *a, **kw: None
        _web_launch.SIGNAL = lambda name: False          # ... and never quits one (gui._exit -> quit_webui)
    except Exception:
        pass
    import backup_manager
    backup_manager.ROOT_DIR = tmp
    backup_manager.ENV_FILE = tmp / ".env"
    backup_manager.SETTINGS_FILE = tmp / "settings.json"
    backup_manager.INSTANCES_FILE = tmp / "instances.json"
    backup_manager.CONFIG_FILE = tmp / "config.json"
    backup_manager.DEFAULT_BACKUP_DIR = tmp / "backups"
    backup_manager.IP_HISTORY_FILE = tmp / "ip_history.json"
    import ip_history
    ip_history.STORE_FILE = tmp / "ip_history.json"
    import server_health                  # server status history of the status sweep: never APP_DIR/runtime
    server_health.STORE_FILE = tmp / "runtime" / "server_health.json"
    import mod_host                       # host-side mod caches (node tags, cards): never APP_DIR/runtime
    mod_host.RUNTIME_ROOT = tmp / "runtime" / "mods"
    # modules of mod "profiles" (mods/profiles/, on sys.path above): their data files point into tmp too
    import system_profiles
    system_profiles.STORE_FILE = tmp / "system_profiles.json"
    system_profiles.USER_HOME = tmp / "home"          # .claude-N of tests
    system_profiles.CLI_WORKDIR_ROOT = tmp / "Vendor-C-Profiles"   # Cli-Profile-N of tests (real: C:\Vendor-C-Profiles)
    import profile_tails                  # tails of deleted SystemProfiles (SPEC 23): nothing real is scanned
    profile_tails.TAILS_LOG = tmp / "logs" / "profile_tails.log"
    profile_tails.BACKUP_ROOT = tmp / "VlessBackups" / "profiles"
    profile_tails.PROXY_DIRS = (tmp / "MyFilesProxy", tmp / "proxys")
    profile_tails.SKILLS_SOURCES = tmp / "sources.json"
    profile_tails.WSL_ENABLED = False
    profile_tails._scan_shortcuts = lambda: []
    profile_tails._credentials = lambda profile: []
    import chrome_launch                  # Chrome instance files of new proxies (SPEC 19.3)
    chrome_launch.BAT_DIRS = [tmp / "proxys", tmp / "MyFilesProxy"]
    chrome_launch.INK_DIRS = [tmp / "proxys" / "ink", tmp / "MyFilesProxy" / "ink", tmp / "proxys"]
    chrome_launch.INSTANCES = tmp / "instances.json"
    import profiles_console               # a test never starts the real Пульт профилей process (SPEC 20)
    if hasattr(profiles_console, "open_console"):
        profiles_console._real_open_console = profiles_console.open_console      # for its own tests
        profiles_console.open_console = lambda popen=None, wait=None: "test"
    try:                                  # its own hard-coded paths next to gui.py
        import claude_accounts
        claude_accounts.STATE_FILE = str(tmp / "claude_accounts.json")
        claude_accounts.INSTANCES_FILE = str(tmp / "instances.json")
    except ImportError:
        pass
    try:
        import gui
    except Exception:
        return
    # new proxies in GUI tests: no background bat/shortcut/PowerShell work for their Chrome (SPEC 19.3);
    # chrome_launch.ensure_instance itself is tested in tests/test_chrome_launch.py
    gui.VlessApp._ensure_chrome_instances = lambda self, ports: None

    # a GUI test never starts a real mod process nor talks to the running app's mod (MODS_CONTRACT.md,
    # stage 4: ensure_running for "service" mods, REFRESH/ACTION/EVENT/IPC relays); mod_host itself stays
    # real for tests/test_mod_host.py - only gui's reference to it launches nothing. Tests that need a
    # control reply patch these attributes on gui.mod_host (mock.patch.object) or use a fake mod on a free port.
    def _no_real_port(name):
        def call(m, *args, **kwargs):
            if getattr(m, "control_port", None) in REAL_PORTS:
                return None
            return getattr(mod_host, name)(m, *args, **kwargs)     # late: module-level patches still apply
        return call

    class _ModHostNoLaunch:
        open_mod = staticmethod(lambda m, popen=None, wait=None, show="SHOW": "test")
        ensure_running = staticmethod(lambda m, popen=None, wait=None, timeout=8.0: False)
        send_control = staticmethod(_no_real_port("send_control"))
        request_control = staticmethod(_no_real_port("request_control"))

        def __getattr__(self, name):
            return getattr(mod_host, name)
    gui.mod_host = _ModHostNoLaunch()
    gui.SETTINGS_FILE = tmp / "settings.json"
    gui.INSTANCES_FILE = tmp / "instances.json"
    gui.CONFIG_FILE = tmp / "config.json"


def _collect_on_the_main_thread_only(every: int = 25) -> None:
    """No automatic cyclic GC in a test run: it would run in whatever thread allocates, and a dead Tk root collected
    in a worker thread aborts the process (Tcl_AsyncDelete). Stage 4 of the mods added worker threads to many GUI
    paths, so one forgotten _release_tk was enough. Collected here between the tests, on the main thread."""
    import gc
    import unittest
    gc.disable()
    run = unittest.TestCase.run
    done = [0]

    def run_then_collect(self, result=None):
        try:
            return run(self, result)
        finally:
            done[0] += 1
            if done[0] % every == 0:
                gc.collect()
    unittest.TestCase.run = run_then_collect


if not getattr(sys, "_vless2socks_test_isolated", False):
    sys._vless2socks_test_isolated = True
    _isolate_data_files()
    _collect_on_the_main_thread_only()
