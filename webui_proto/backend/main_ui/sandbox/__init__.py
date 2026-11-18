"""Sandbox host of the main window web UI: demo data in memory + mocked side effects.

Each tab: main_ui/sandbox/<tab>.py with
    SEED = {...}  or  def seed() -> dict        # its part of the state: state["<tab>"] = ...
    @sb_op("<tab>.<name>") def fn(state: dict, args: dict) -> dict
Op names and reply shapes are THE SAME as host_web/<tab>.py (API_MAIN.md) - the backend routers cannot tell the
two apart. Shared demo nodes live in state["nodes"] (nodes.py): every tab reads them, proxies/overview change them.
"""

from __future__ import annotations

import copy
import importlib
from typing import Any, Callable

OPS: dict[str, Callable] = {}
TABS = ("nodes", "app", "overview", "proxies", "mods", "settings", "backup", "wsl", "update")


def sb_op(name: str) -> Callable:
    def deco(fn: Callable) -> Callable:
        OPS[name] = fn
        return fn
    return deco


def seed_all() -> dict[str, Any]:
    state: dict[str, Any] = {}
    for tab in TABS:
        try:
            mod = importlib.import_module(f"main_ui.sandbox.{tab}")
        except ModuleNotFoundError as e:
            if e.name != f"main_ui.sandbox.{tab}":
                raise
            continue
        if hasattr(mod, "seed"):
            part = mod.seed()
        else:
            part = copy.deepcopy(getattr(mod, "SEED", None))
        if part is not None:
            state[tab] = part
    return state
