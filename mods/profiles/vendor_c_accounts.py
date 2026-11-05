#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Vendor C account of a proxy port, through SystemProfile (SYSTEM_PROFILE_SPEC.md 9.1).

The account of a socket is the CLI profile of the SystemProfile pinned to that port:
``%USERPROFILE%\\.claude-<id>\\.claude.json`` (oauthAccount). A port without a SystemProfile has no account:
no port table, no guess by port number, no remembered email from instances.json or a cache.

``vendor_c_sync.py --port P`` (run by the CLI bat at start and exit) stores the detected email in the
SystemProfile: through the GUI (IPC ``SP_SET_EMAIL``) while it runs - the GUI owns system_profiles.json -
or straight into the file when it does not. It never writes instances.json.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Optional

# Mod "profiles" (MODS_STAGE4_PLAN.md 5.B): this file lives in <APP_DIR>/mods/profiles. MOD_DIR first (its own
# modules: system_profiles), APP_DIR right after it (host libraries: vless2socks.paths, settings_manager).
MOD_DIR = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.dirname(MOD_DIR))
VLESS2SOCKS_DIR = APP_DIR                       # old name (scripts read it)
if MOD_DIR not in sys.path:
    sys.path.insert(0, MOD_DIR)
if APP_DIR not in sys.path:
    sys.path.insert(sys.path.index(MOD_DIR) + 1, APP_DIR)

import system_profiles as sp  # noqa: E402


def _port(port) -> Optional[int]:
    try:
        return int(port)
    except (ValueError, TypeError):
        return None


def get_system_profile(port) -> Optional[dict[str, Any]]:
    """The SystemProfile pinned to the port, from system_profiles.json (None: no profile or no readable store)."""
    port = _port(port)
    if port is None:
        return None
    try:
        return sp.profile_for_port(sp.load(), port)
    except (sp.SystemProfileError, OSError, ValueError):
        return None


def get_profile_dir(port) -> Optional[str]:
    """%USERPROFILE%\\.claude-<id> of the port's SystemProfile."""
    profile = get_system_profile(port)
    return str(sp.USER_HOME / f".claude-{profile['id']}") if profile else None


def get_default_account_num(port, cfg: Optional[dict] = None) -> int:
    """Profile number of the port = its SystemProfile id; 0 = the port has no SystemProfile.
    ``cfg`` is ignored (kept for old callers: vendor_c_account_num in instances.json was only a stored guess)."""
    profile = get_system_profile(port)
    return int(profile["id"]) if profile else 0


def get_vendor_c_config_candidates(port, account_num: Optional[int] = None) -> list[str]:
    """[<profile dir>\\.claude.json] of the port's SystemProfile, [] without one."""
    profile_dir = get_profile_dir(port)
    return [os.path.join(profile_dir, ".claude.json")] if profile_dir else []


# Backward-compatible alias
get_claude_config_candidates = get_vendor_c_config_candidates


def parse_vendor_c_config(config_path: str) -> dict[str, Any]:
    """Parses oauthAccount block from a profile configuration file."""
    if not os.path.exists(config_path):
        return {}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}

        oauth = data.get("oauthAccount") or {}
        email = (oauth.get("emailAddress") or "").strip()
        display_name = (oauth.get("displayName") or oauth.get("fullName") or "").strip()
        org_type = (oauth.get("organizationType") or "").strip()
        account_uuid = (oauth.get("accountUuid") or "").strip()

        return {
            "email": email,
            "display_name": display_name,
            "org_type": org_type,
            "account_uuid": account_uuid,
            "logged_in": bool(email),
            "config_path": config_path,
        }
    except Exception:
        return {}


# Backward-compatible alias
parse_claude_config = parse_vendor_c_config


def get_vendor_c_account_for_port(port, cfg: Optional[dict] = None) -> dict[str, Any]:
    """Account signed in in the CLI profile of the port's SystemProfile. Signed out there = not signed in."""
    profile = get_system_profile(port)
    candidates = get_vendor_c_config_candidates(port)
    info: dict[str, Any] = {
        "port": _port(port),
        "account_num": int(profile["id"]) if profile else 0,
        "profile_id": int(profile["id"]) if profile else None,
        "email": "",
        "name": "",
        "org_type": "",
        "logged_in": False,
        "config_path": candidates[0] if candidates else "",
        "is_vendor_c": profile is not None,
    }
    for path in candidates:
        parsed = parse_vendor_c_config(path)
        if parsed.get("email"):
            info.update(email=parsed["email"], name=parsed["display_name"], org_type=parsed["org_type"], logged_in=True)
    return info


# Backward-compatible alias
get_claude_account_for_port = get_vendor_c_account_for_port


def sync_vendor_c_account(port, notify_ipc: bool = True) -> dict[str, Any]:
    """Store the detected email in the port's SystemProfile: via the running GUI (it owns the file), else in
    system_profiles.json directly. A port without a SystemProfile: nothing is written."""
    info = get_vendor_c_account_for_port(port)
    info["stored"] = ""
    pid = info["profile_id"]
    if pid is None:
        return info
    if notify_ipc:
        try:
            from vless2socks.ipc_server import send_ipc_request
            resp = send_ipc_request(f"SP_SET_EMAIL {pid} {info['email']}".strip())
        except Exception:
            resp = None
        if resp is not None and resp != "UNKNOWN":      # UNKNOWN: a GUI from before SystemProfile, not the file's owner
            try:
                ok = bool(json.loads(resp).get("ok"))
            except ValueError:
                ok = False
            info["stored"] = "gui" if ok else f"gui refused: {resp}"
            return info
    try:
        data = sp.load()
        sp.set_email(data, pid, info["email"])
        sp.save(data)
        info["stored"] = "file"
    except (sp.SystemProfileError, OSError, ValueError) as e:
        info["stored"] = f"failed: {e}"
    return info


# Backward-compatible and profile aliases
get_default_profile_num = get_default_account_num
sync_claude_account = sync_vendor_c_account


def main():
    parser = argparse.ArgumentParser(description="Store the Vendor C account of a port in its SystemProfile.")
    parser.add_argument("--port", type=int, default=1015, help="SOCKS5 port (default: 1015)")
    parser.add_argument("--quiet", action="store_true", help="Suppress console output")
    args = parser.parse_args()

    info = sync_vendor_c_account(args.port)
    if not args.quiet:
        if info["profile_id"] is None:
            print(f"[Vendor C Sync] Порт {args.port}: нет SystemProfile - ничего не записано")
        else:
            email_str = info["email"] if info["logged_in"] else "Не авторизован"
            print(f"[Vendor C Sync] Порт {info['port']} -> Profile-{info['profile_id']}: {email_str} ({info['stored']})")


if __name__ == "__main__":
    main()
