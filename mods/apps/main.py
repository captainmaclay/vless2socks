"""Entry of mod "apps" (MODS_CONTRACT.md): the Приложения window (TUN for applications) and its Watcher.

    pythonw mods/apps/main.py [--background]          (dev)
    vless2socks.exe --mod apps [--background]          (frozen: mod_host.run_mod_in_process -> runpy)
"""

import sys
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = MOD_DIR.parent.parent                 # mods/apps -> app root

for _p in (str(APP_DIR), str(MOD_DIR)):             # MOD_DIR first: the mod's own modules win
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

if __name__ == "__main__":
    import apps_console
    sys.exit(apps_console.main())
