"""Stage 4 of the mods (MODS_STAGE4_PLAN.md 5.C step 6, MODS_CONTRACT.md "Stage 4"): SystemProfile lives in
mod "profiles" only.

- no host module imports a moved module (system_profiles, profile_tails, profile_delete, vendor_c_accounts,
  claude_accounts, wsl_gui_update) nor anything of mods/ (AST scan, so comments and strings do not count);
- the moved modules have no copies left in the project root (a stale root copy would shadow the mod's one
  in the frozen exe and in dev);
- VlessApp has no ``_sp_*`` attributes and no ``system_profiles_data``; ProxyInstance no ``refresh_sp_lock``;
- every text key the mod looks up exists (host i18n.TRANSLATIONS["en"] or the mod's own texts.TEXTS["en"]).
"""

from __future__ import annotations

import ast
import os
import sys
import unittest
from pathlib import Path

import tests  # noqa: F401  - temp data files, mods/profiles on sys.path

APP_DIR = Path(__file__).resolve().parent.parent
MODS_DIR = APP_DIR / "mods"
PROFILES_DIR = MODS_DIR / "profiles"

MOVED = ("system_profiles", "profile_tails", "profile_delete", "vendor_c_accounts", "claude_accounts",
         "wsl_gui_update")
# root scripts kept for external callers (.bat files run them by path): they put mods/profiles on sys.path
# themselves and import the mod's module on purpose - they are entry points, not host modules
SCRIPT_SHIMS = {"vendor_c_sync.py", "claude_account_sync.py"}
TEXT_FUNCS = {"t", "tr", "_t", "_tr"}


def _host_files() -> list:
    """Host modules: *.py in the project root (minus the script shims) and the vless2socks package."""
    files = [p for p in APP_DIR.glob("*.py") if p.name not in SCRIPT_SHIMS]
    files += [p for p in (APP_DIR / "vless2socks").rglob("*.py") if "__pycache__" not in p.parts]
    return sorted(files)


def _mod_module_names() -> set:
    """Top-level module names that only a mod provides (mods/<id>/*.py not shadowed by a host module)."""
    root = {p.stem for p in APP_DIR.glob("*.py")}
    names = set()
    for mod_dir in MODS_DIR.iterdir() if MODS_DIR.is_dir() else ():
        if (mod_dir / "manifest.json").is_file():
            names |= {p.stem for p in mod_dir.glob("*.py")} - root
    return names


def _imports(tree: ast.AST) -> list:
    """(lineno, top-level module name) of every import, also importlib.import_module("x") / __import__("x")."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, a.name.split(".")[0]) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                found.append((node.lineno, node.module.split(".")[0]))
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name in ("import_module", "__import__"):
                found.append((node.lineno, node.args[0].value.split(".")[0]))
    return found


class HostImportsNoModCode(unittest.TestCase):
    def test_host_modules_import_no_moved_module_nor_mod_code(self):
        forbidden = set(MOVED) | _mod_module_names() | {"mods"}
        bad = []
        for path in _host_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for line, name in _imports(tree):
                if name in forbidden:
                    bad.append(f"{path.relative_to(APP_DIR)}:{line} imports {name}")
        self.assertEqual(bad, [], "host modules must reach mods only through manifests and IPC")

    def test_scan_sees_the_moved_modules(self):
        """Guards the scan itself: the mod's modules are found where the plan put them."""
        names = _mod_module_names()
        for name in MOVED:
            self.assertIn(name, names)
        self.assertIn("profiles_console", names)

    def test_no_root_copies_of_moved_modules(self):
        left = [n for n in MOVED if (APP_DIR / f"{n}.py").exists()]
        self.assertEqual(left, [], "moved to mods/profiles/ - a root copy would shadow the mod's module")
        for name in MOVED:
            self.assertTrue((PROFILES_DIR / f"{name}.py").is_file(), name)

    def test_moved_modules_import_from_the_mod_folder(self):
        for name in MOVED:
            mod = sys.modules.get(name) or __import__(name)
            self.assertEqual(Path(mod.__file__).resolve().parent, PROFILES_DIR.resolve(), name)

    def test_gui_source_has_no_profile_store(self):
        tree = ast.parse((APP_DIR / "gui.py").read_text(encoding="utf-8"))
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        names |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        gone = {"system_profiles_data", "system_profiles_error", "_selected_sp", "SP_CARD",
                "SP_PICK_PAGE", "CONSOLE_AUTOSTART_KEY", "vendor_c_display", "_sp_rows"}
        self.assertEqual(sorted(names & gone), [])
        self.assertEqual(sorted(n for n in names if n.startswith("_sp_")), [])


class VlessAppHasNoSpMembers(unittest.TestCase):
    def test_no_sp_methods_or_data(self):
        import gui
        sp = sorted(n for n in dir(gui.VlessApp) if n.startswith("_sp_") or n.startswith("sp_"))
        self.assertEqual(sp, [])
        self.assertFalse(hasattr(gui.VlessApp, "system_profiles_data"))
        self.assertFalse(hasattr(gui, "system_profiles"))
        self.assertFalse(hasattr(gui.ProxyInstance, "refresh_sp_lock"))
        for renamed in ("_node_lock_reason", "_tagged_upkeep", "_rotate_bridges"):
            self.assertTrue(hasattr(gui.VlessApp, renamed), renamed)
        self.assertTrue(hasattr(gui.ProxyInstance, "refresh_route_lock"))

    def test_no_sp_host_commands(self):
        import mod_cards
        self.assertEqual([c for c in mod_cards.HOST_COMMANDS if c.startswith("sp.")], [])
        for cmd in ("node.copy_ip", "node.bridge_setup", "node.show", "view.section"):
            self.assertIn(cmd, mod_cards.HOST_COMMANDS)


def _text_keys(path: Path) -> list:
    """(lineno, key) of t("key") / tr("key", lang) / texts.t("key") / i18n.t("key") calls."""
    keys = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        arg = node.args[0]
        if name in TEXT_FUNCS and isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            keys.append((node.lineno, arg.value))
    return keys


class ModTextKeysExist(unittest.TestCase):
    def test_every_key_used_by_the_mod_exists(self):
        import i18n
        known = set(i18n.TRANSLATIONS["en"])
        try:
            import texts
            known |= set(texts.TEXTS["en"])
        except ImportError:
            pass
        missing = []
        for path in sorted(PROFILES_DIR.glob("*.py")):
            for line, key in _text_keys(path):
                if key not in known:
                    missing.append(f"{path.name}:{line} {key}")
        self.assertEqual(missing, [], "keys used in mods/profiles/*.py missing from i18n.TRANSLATIONS['en'] "
                                      "and texts.TEXTS['en']")

    def test_mod_texts_have_both_languages(self):
        try:
            import texts
        except ImportError:
            self.skipTest("mods/profiles/texts.py not present")
        self.assertEqual(set(texts.TEXTS["ru"]), set(texts.TEXTS["en"]))

    def test_scan_finds_keys(self):
        """Guards the scan: the mod does look texts up (cards / node tags)."""
        found = [k for p in PROFILES_DIR.glob("*.py") for _, k in _text_keys(p)]
        self.assertIn("sp_not_pinned", found)


if __name__ == "__main__":
    unittest.main()
