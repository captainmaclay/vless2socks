"""Entry of mod "profiles" (MODS_CONTRACT.md): the Пульт профилей window.

    pythonw mods/profiles/main.py                     (dev)
    vless2socks.exe --mod profiles                     (frozen: mod_host.run_mod_in_process -> runpy)

Also exposes SP_BACKUP_EXPORT / SP_BACKUP_IMPORT IPC helpers so host processes and scripts
can invoke portable .v2sprof backup/restore consistently across vless2socks and vless2socksLite.
"""

import json
import sys
from pathlib import Path
from typing import Optional

MOD_DIR = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = MOD_DIR.parent.parent                 # mods/profiles -> app root

for _p in (str(APP_DIR), str(MOD_DIR)):             # MOD_DIR first: the mod's own modules win
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

SP_BACKUP_EXPORT = "SP_BACKUP_EXPORT"
SP_BACKUP_IMPORT = "SP_BACKUP_IMPORT"
BACKUP_IPC_COMMANDS = (SP_BACKUP_EXPORT, SP_BACKUP_IMPORT)


def handle_backup_ipc(line: str, *, store=None, host=None, store_path: Optional[Path] = None) -> str:
    """Handle ``SP_BACKUP_EXPORT`` / ``SP_BACKUP_IMPORT`` IPC commands directly via Store."""
    import store as _store_mod

    st = store if store is not None else _store_mod.Store(host=host, path=store_path)
    return st.handle_ipc(line)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] in ("--backup-export", "--backup-import"):
        cmd = SP_BACKUP_EXPORT if sys.argv[1] == "--backup-export" else SP_BACKUP_IMPORT
        payload = sys.argv[2] if len(sys.argv) >= 3 else "{}"
        reply = handle_backup_ipc(f"{cmd} {payload}")
        print(reply)
        try:
            ok = bool(json.loads(reply).get("ok"))
        except ValueError:
            ok = False
        sys.exit(0 if ok else 1)

    import profiles_console
    sys.exit(profiles_console.main())
