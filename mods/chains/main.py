"""Entry of mod "chains" (MODS_CONTRACT.md "# Mod chains"): the Цепочки window and its Watcher.

    pythonw mods/chains/main.py [--background]          (dev)
    vless2socks.exe --mod chains [--background]          (frozen: mod_host.run_mod_in_process -> runpy)
"""

import sys
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = MOD_DIR.parent.parent                 # mods/chains -> app root

for _p in (str(APP_DIR), str(MOD_DIR)):             # MOD_DIR first: the mod's own modules win
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

if __name__ == "__main__":
    import chains_console
    sys.exit(chains_console.main())
