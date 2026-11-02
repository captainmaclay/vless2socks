"""Regression: the Options-tab launchers generator row (and its guide modal) was removed.

The .bat / .lnk / .ico generators themselves stay (vless2socks.ink, generate_proxys.py,
setup_helpers/07_generate_chrome_instances.py); only the GUI entry point is gone.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import i18n

REMOVED_KEYS = (
    "btn_launchers_guide", "lbl_launchers_guide_title", "lbl_launchers_guide_desc",
    "dlg_launchers_title", "btn_quick_generate_launchers", "btn_copy_prompt", "btn_prompt_copied",
    "btn_open_proxy_dir", "launchers_generated_success", "launchers_generating",
)


class TestLaunchersRowRemoved(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Never a bare VlessApp(): the sandbox has temp settings / instances and no kill paths.
        from unittest import mock
        from tests.ui_sandbox import Sandbox
        import vless2socks.ink as ink
        # Any call into the generator would write the real C:\MyFiles\Proxy: record it instead
        cls.generated = []
        cls._gen_patch = mock.patch.object(
            ink, "generate_proxy_workspace",
            side_effect=lambda **kw: cls.generated.append(kw) or {"workspace": kw.get("target_dir")})
        cls._gen_patch.start()
        cls.sb = Sandbox(language="ru")
        cls.app = cls.sb.app
        cls.app.withdraw()  # keep window hidden during tests

    @classmethod
    def tearDownClass(cls):
        try:
            cls.sb.close()
        finally:
            cls._gen_patch.stop()

    def test_handlers_removed(self):
        self.assertFalse(hasattr(gui.VlessApp, "open_launchers_guide_modal"))
        self.assertFalse(hasattr(gui.VlessApp, "run_quick_launcher_generation"))

    def test_i18n_keys_removed(self):
        for lang, table in i18n.TRANSLATIONS.items():
            for key in REMOVED_KEYS:
                self.assertNotIn(key, table, f"{lang}: {key}")

    def test_options_tab_has_no_generator_row(self):
        self.app.update_idletasks()

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)

        texts = []
        for w in walk(self.app):
            try:
                texts.append(str(w.cget("text")))
            except Exception:
                pass
        joined = "\n".join(texts)
        for needle in ("Генератор батников", "Сгенерировать / обновить", "Как создать батники",
                       "lbl_launchers_guide", "btn_quick_generate_launchers"):
            self.assertNotIn(needle, joined)
        self.assertEqual(self.generated, [])
        self.assertEqual(self.sb.kill_attempts, [])


if __name__ == "__main__":
    unittest.main()
