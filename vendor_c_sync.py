#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Entry point for CLI launcher sync scripts (Vendor C).

Run as `python C:\\MyFiles\\vless2socks\\vendor_c_sync.py --port N` (generated .bat files). Since stage 4 the
implementation lives in the profiles mod (mods/profiles/vendor_c_accounts.py)."""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROFILES_MOD_DIR = os.path.join(_HERE, "mods", "profiles")
for _p in (_HERE, _PROFILES_MOD_DIR):      # mod dir ends up first
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vendor_c_accounts import main  # noqa: E402

if __name__ == "__main__":
    main()
