"""Window "Пакетное добавление .conf" and VlessApp.add_conf_batch.

No window is ever shown: the dialog is built with show=False, the app stays withdrawn or at alpha 0, the clipboard and
the drop are faked (the user's real clipboard is never read or written). Demo data only.
"""

import ctypes
import json
import shutil
import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tests  # noqa: F401  isolated data and ports

import conf_batch
import conf_batch_dialog as cbd
import i18n
import win_files
from conf_batch import ConfItem
from tests.layout_audit import audit
from tests.ui_sandbox import Sandbox
from vless2socks.url import parse_proxy_url

KEY = "cFakeFakeFakeFakeFakeFakeFakeFakeFakeFakeFao="
PUB = "dFakeFakeFakeFakeFakeFakeFakeFakeFakeFakeFao="


def conf_text(host="203.0.113.10", key=KEY, extra=""):
    return (f"[Interface]\nPrivateKey = {key}\nAddress = 10.8.0.2/32\n{extra}\n"
            f"[Peer]\nPublicKey = {PUB}\nEndpoint = {host}:51820\nAllowedIPs = 0.0.0.0/0\n")


def item(name="Финляндия", kind="wireguard", provider="", error="", duplicate="", host="203.0.113.10"):
    return ConfItem(source=f"C:\\demo\\{name}.conf", name=name, kind="" if error else kind, provider=provider,
                    url="" if error else f"wireguard://{host}:51820?pk=x&peer_pk=y#{name}",
                    endpoint="" if error else f"{host}:51820", error=error, duplicate=duplicate)


def fake_mark(items, existing):
    return items


class FakeKey(SimpleNamespace):
    def __init__(self, keycode=86, keysym="v", state=4, widget=None):
        super().__init__(keycode=keycode, keysym=keysym, state=state, widget=widget)


class Dialog(unittest.TestCase):
    """A dialog on a withdrawn root: nothing on screen."""

    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.added = []
        self.lang = i18n.get_current_language()
        i18n._CURRENT_LANGUAGE = "ru"
        self.clip_files = mock.patch.object(cbd.win_files, "clipboard_files", return_value=[], create=True)
        self.clip_files_mock = self.clip_files.start()
        self.dlg = self.make()
        self.clip_text = mock.patch.object(self.dlg.win, "selection_get", side_effect=tk.TclError("empty"))
        self.clip_text_mock = self.clip_text.start()

    def tearDown(self):
        self.clip_text.stop()
        self.clip_files.stop()
        i18n._CURRENT_LANGUAGE = self.lang
        if self.dlg.alive():
            self.dlg.cancel()
        self.root.update_idletasks()        # ttk's pending <<ThemeChanged>> would run after the destroy
        self.root.destroy()
        self.root = None

    def make(self, **kw):
        kw.setdefault("existing", lambda: [])
        return cbd.ConfBatchDialog(self.root, self.added.extend, scale=1.0, show=False, **kw)

    def fill(self, *items):
        with mock.patch.object(conf_batch, "read_paths", return_value=list(items)), \
                mock.patch.object(conf_batch, "mark_duplicates", side_effect=fake_mark):
            self.dlg.add_paths(["x"])

    def status(self):
        return self.dlg.lbl_status.cget("text")


class TestList(Dialog):
    def test_built_hidden(self):
        self.assertEqual(self.dlg.win.state(), "withdrawn")
        self.assertEqual(self.dlg.lbl_count.cget("text"), "Будет добавлено: 0")
        self.assertEqual(self.dlg.btn_add.cget("state"), tk.DISABLED)

    def test_boxes_by_default(self):
        self.fill(item("a"), item("b", error="битый файл"), item("c", duplicate="Proxy 1"))
        self.assertEqual([r.checked for r in self.dlg.rows], [True, False, False])
        self.assertEqual(self.dlg.lbl_count.cget("text"), "Будет добавлено: 1")
        self.assertEqual(self.dlg.btn_add.cget("state"), tk.NORMAL)

    def test_error_row_cannot_be_checked(self):
        self.fill(item("b", error="битый файл"))
        self.dlg.toggle(0)
        self.assertFalse(self.dlg.rows[0].checked)
        self.assertEqual(self.dlg.chosen(), [])

    def test_duplicate_can_be_switched_on(self):
        self.fill(item("c", duplicate="Proxy 1"))
        self.dlg.toggle(0)
        self.assertEqual(len(self.dlg.chosen()), 1)
        self.assertTrue(self.dlg.rows[0].var.get())

    def test_status_and_type_texts(self):
        self.fill(item("a"), item("b", provider="airvpn"), item("c", kind="amneziawg", duplicate="Proxy 1"),
                  item("d", error="битый файл"), item("e", duplicate=conf_batch.IN_THIS_LIST))
        self.assertEqual([r.status_text for r in self.dlg.rows],
                         ["готово", "готово", "дубликат: Proxy 1", "ошибка: битый файл", "дубликат: в этом списке"])
        self.assertEqual([cbd.type_title(r.item) for r in self.dlg.rows],
                         ["WireGuard", "AirVPN", "AmneziaWG", "", "WireGuard"])
        self.assertEqual([cbd.badge_of(r.item)[0] for r in self.dlg.rows], ["WG", "AV", "AWG", "!", "WG"])

    def test_long_status_is_cut_with_the_full_text_kept(self):
        self.fill(item("b", error="очень длинный текст ошибки " * 20))
        row = self.dlg.rows[0]
        self.assertTrue(row.status_lbl.cget("text").endswith("…"))
        self.assertTrue(row.status_text.endswith("ошибки"))

    def test_edited_name_is_what_gets_added(self):
        self.fill(item("a"))
        self.dlg.rows[0].name_var.set("Мой сервер")
        self.dlg.confirm()
        self.assertEqual(self.added[0].name, "Мой сервер")

    def test_emptied_name_falls_back_to_the_file_name(self):
        self.fill(item("a"))
        self.dlg.rows[0].name_var.set("   ")
        self.dlg.confirm()
        self.assertEqual(self.added[0].name, "a")

    def test_repeat_goes_to_the_end_and_duplicates_are_rechecked(self):
        self.dlg.existing = lambda: [("Старый", conf_batch.read_text(conf_text("198.51.100.7"))[0].url)]
        with mock.patch.object(conf_batch, "read_paths", side_effect=lambda p: conf_batch.read_text(p[0])):
            self.dlg.add_paths([conf_text("203.0.113.1")])
            self.dlg.add_paths([conf_text("203.0.113.2")])
            self.dlg.add_paths([conf_text("203.0.113.1")])
            self.dlg.add_paths([conf_text("198.51.100.7")])
        rows = self.dlg.rows
        self.assertEqual([r.item.endpoint for r in rows],
                         ["203.0.113.1:51820", "203.0.113.2:51820", "203.0.113.1:51820", "198.51.100.7:51820"])
        self.assertEqual([r.item.duplicate for r in rows], ["", "", conf_batch.IN_THIS_LIST, "Старый"])
        self.assertEqual([r.checked for r in rows], [True, True, False, False])
        self.dlg.remove(0)                          # its twin takes over and gets its box
        self.assertEqual([r.item.duplicate for r in self.dlg.rows], ["", "", "Старый"])
        self.assertEqual([r.checked for r in self.dlg.rows], [True, True, False])

    def test_a_box_set_by_the_user_survives_a_recheck(self):
        self.fill(item("a"), item("b"))
        self.dlg.toggle(0)
        self.fill(item("c"))
        self.assertEqual([r.checked for r in self.dlg.rows], [False, True, True])

    def test_remove_updates_the_count(self):
        self.fill(item("a"), item("b"))
        with mock.patch.object(conf_batch, "mark_duplicates", side_effect=fake_mark):
            self.dlg.remove(1)
        self.assertEqual([r.item.name for r in self.dlg.rows], ["a"])
        self.assertEqual(self.dlg.lbl_count.cget("text"), "Будет добавлено: 1")

    def test_no_secret_in_any_widget(self):
        self.dlg.add_text(conf_text())
        self.assertTrue(self.dlg.rows[0].checked)

        def texts(w):
            for child in w.winfo_children():
                try:
                    yield str(child.cget("text"))
                except tk.TclError:
                    pass
                yield from texts(child)
        self.assertNotIn(KEY, " ".join(texts(self.dlg.win)))
        self.assertNotIn(KEY, self.dlg.rows[0].name_var.get())

    def test_scrollbar_only_for_a_long_list(self):
        self.dlg._on_scroll("0.0", "0.4")
        self.assertTrue(self.dlg.scrollbar.grid_info())
        self.dlg._on_scroll("0.0", "1.0")
        self.assertFalse(self.dlg.scrollbar.grid_info())

    def test_wheel_only_moves_a_long_list(self):
        with mock.patch.object(self.dlg.canvas, "yview", return_value=(0.0, 1.0)), \
                mock.patch.object(self.dlg.canvas, "yview_scroll") as scroll:
            self.dlg._on_wheel(SimpleNamespace(delta=-120))
            scroll.assert_not_called()
        with mock.patch.object(self.dlg.canvas, "yview", return_value=(0.0, 0.4)), \
                mock.patch.object(self.dlg.canvas, "yview_scroll") as scroll:
            self.dlg._on_wheel(SimpleNamespace(delta=-120))
            scroll.assert_called_once_with(1, "units")


class TestZone(Dialog):
    def test_frame_is_dashed_with_the_promised_texts(self):
        self.dlg.draw_zone()
        z = self.dlg.zone
        self.assertTrue(z.itemcget(self.dlg.zone_rect, "dash"))
        texts = [z.itemcget(i, "text") for i in z.find_withtag("drawn") if z.type(i) == "text"]
        self.assertIn("Перетащите сюда файлы .conf", texts)
        hint = next(x for x in texts if "Ctrl+V" in x)
        for word in ("WireGuard", "AirVPN", "AmneziaWG", ".zip", "папку"):
            self.assertIn(word, hint)
        self.assertEqual(self.dlg.btn_pick.cget("text"), "Выбрать файлы…")

    def outline(self):
        return self.dlg.zone.itemcget(self.dlg.zone_rect, "outline")

    def test_hover_changes_the_frame(self):
        self.dlg.draw_zone()
        calm = self.outline()
        self.dlg._set_hover(True)
        self.assertNotEqual(self.outline(), calm)
        self.dlg._set_hover(False)
        self.assertEqual(self.outline(), calm)

    def test_flash_after_files_then_back(self):
        self.dlg.draw_zone()
        calm = self.outline()
        self.fill(item("a"))
        self.assertTrue(self.dlg.zone_flash)
        self.assertNotEqual(self.outline(), calm)
        self.dlg._flash_end()
        self.assertEqual(self.outline(), calm)

    def test_click_and_button_open_the_file_dialog_with_the_filter(self):
        with mock.patch.object(cbd.filedialog, "askopenfilenames", return_value=("C:\\a.conf", "C:\\b.zip")) as ask, \
                mock.patch.object(conf_batch, "read_paths", return_value=[item("a")]) as read:
            self.dlg.btn_pick.invoke()
        read.assert_called_once_with(["C:\\a.conf", "C:\\b.zip"])
        self.assertIn("*.conf *.zip", str(ask.call_args.kwargs["filetypes"]))
        self.assertTrue(self.dlg.zone.bind("<Button-1>"))
        with mock.patch.object(cbd.filedialog, "askopenfilenames", return_value="") as ask:
            self.dlg.pick_files()
        ask.assert_called_once()
        self.assertEqual(len(self.dlg.rows), 1)     # cancelled: nothing changes

    def test_drop_goes_to_the_list_and_stops_with_the_window(self):
        off = mock.Mock()
        with mock.patch.object(cbd.win_files, "enable_drop", return_value=off, create=True) as enable:
            self.dlg.enable_drop()
        widget, on_files = enable.call_args.args
        self.assertIs(widget, self.dlg.win)
        with mock.patch.object(conf_batch, "read_paths", return_value=[item("a")]) as read:
            on_files(["C:\\a.conf"])
        read.assert_called_once_with(["C:\\a.conf"])
        self.dlg.cancel()
        off.assert_called_once()

    def test_a_failed_drop_leaves_the_window_working(self):
        with mock.patch.object(cbd.win_files, "enable_drop", side_effect=OSError("нет"), create=True):
            self.dlg.enable_drop()
        self.assertIn("Перетаскивание не включилось", self.status())

    def test_nothing_read_is_a_status_not_a_row(self):
        with mock.patch.object(conf_batch, "read_paths", return_value=[]):
            self.dlg.add_paths(["C:\\пусто"])
        self.assertEqual(self.dlg.rows, [])
        self.assertEqual(self.status(), "Конфиги .conf не найдены")


class TestPaste(Dialog):
    def test_files_come_first(self):
        self.clip_files_mock.return_value = ["C:\\a.conf"]
        self.clip_text_mock.side_effect = None
        self.clip_text_mock.return_value = conf_text()
        with mock.patch.object(conf_batch, "read_paths", return_value=[item("a")]) as read, \
                mock.patch.object(conf_batch, "read_text") as read_text:
            self.dlg.paste()
        read.assert_called_once_with(["C:\\a.conf"])
        read_text.assert_not_called()

    def test_text_when_no_files(self):
        self.clip_text_mock.side_effect = None
        self.clip_text_mock.return_value = conf_text()
        self.dlg.paste()
        self.assertEqual(self.dlg.rows[0].item.kind, "wireguard")

    def test_empty_clipboard_is_a_hint_not_a_messagebox(self):
        with mock.patch("tkinter.messagebox.showwarning") as box:
            self.dlg.paste()
        box.assert_not_called()
        self.assertEqual(self.status(), "В буфере нет ни файлов, ни текста конфига")
        self.assertEqual(self.dlg.rows, [])

    def test_clipboard_files_failure_falls_back_to_text(self):
        self.clip_files_mock.side_effect = OSError("занят")
        self.clip_text_mock.side_effect = None
        self.clip_text_mock.return_value = conf_text()
        self.dlg.paste()
        self.assertEqual(len(self.dlg.rows), 1)

    def test_ctrl_v_under_both_layouts(self):
        for key in (FakeKey(), FakeKey(keysym="V"), FakeKey(keysym="Cyrillic_em"), FakeKey(keycode=0, keysym="Cyrillic_EM")):
            self.assertTrue(cbd.is_paste_key(key), key)
        self.assertFalse(cbd.is_paste_key(FakeKey(state=0)))
        self.assertFalse(cbd.is_paste_key(FakeKey(keycode=67, keysym="c")))
        with mock.patch.object(self.dlg, "paste") as paste:
            self.assertEqual(self.dlg._on_ctrl_key(FakeKey(keysym="Cyrillic_em", widget=self.dlg.win)), "break")
        paste.assert_called_once()

    def test_virtual_paste_event(self):
        with mock.patch.object(self.dlg, "paste") as paste:
            self.dlg.win.event_generate("<<Paste>>", when="now")
            self.root.update()
        paste.assert_called_once()

    def test_name_field_keeps_plain_text_but_passes_files_and_configs_on(self):
        self.fill(item("a"))
        with mock.patch.object(self.dlg, "paste") as paste:
            self.clip_text_mock.side_effect = None
            self.clip_text_mock.return_value = "просто имя"
            self.assertIsNone(self.dlg._on_entry_ctrl_key(FakeKey()))
            paste.assert_not_called()
            self.clip_text_mock.return_value = conf_text()
            self.assertEqual(self.dlg._on_entry_ctrl_key(FakeKey(keysym="Cyrillic_em")), "break")
            self.clip_text_mock.return_value = "просто имя"
            self.clip_files_mock.return_value = ["C:\\a.conf"]
            self.assertEqual(self.dlg._entry_paste(), "break")
            self.assertEqual(paste.call_count, 2)
        entry = next(c for c in self.dlg.list.winfo_children() if isinstance(c, tk.Entry))
        self.assertEqual(entry.bindtags()[0], self.dlg._entry_tag)
        with mock.patch.object(self.dlg, "paste") as paste:
            self.assertIsNone(self.dlg._on_paste_event(FakeKey(widget=entry)))
        paste.assert_not_called()


class TestResult(Dialog):
    def test_confirm_adds_only_the_chosen_and_closes(self):
        self.fill(item("a"), item("b", error="битый файл"), item("c", duplicate="Proxy 1"), item("d", duplicate="Proxy 2"))
        self.dlg.toggle(3)
        self.dlg.confirm()
        self.assertEqual([i.name for i in self.added], ["a", "d"])
        self.assertEqual([i.name for i in self.dlg.result], ["a", "d"])
        self.assertFalse(self.dlg.alive())

    def test_nothing_chosen_keeps_the_window(self):
        self.fill(item("b", error="битый файл"))
        self.dlg.confirm()
        self.assertEqual(self.added, [])
        self.assertTrue(self.dlg.alive())

    def test_failure_keeps_the_list(self):
        self.dlg.on_add = mock.Mock(side_effect=RuntimeError("нет портов"))
        self.fill(item("a"))
        self.dlg.confirm()
        self.assertTrue(self.dlg.alive())
        self.assertIn("нет портов", self.status())
        self.assertIsNone(self.dlg.result)

    def test_escape_and_cancel_close_without_adding(self):
        self.fill(item("a"))
        self.assertTrue(self.dlg.win.bind("<Escape>"))
        self.dlg.cancel()
        self.assertFalse(self.dlg.alive())
        self.assertEqual(self.added, [])
        self.assertIsNone(self.dlg.result)

    def test_en_texts_exist(self):
        ru, en = i18n.TRANSLATIONS["ru"], i18n.TRANSLATIONS["en"]
        keys = {k for k in ru if k.startswith("cb_") or k.endswith("_conf_batch")}
        self.assertGreater(len(keys), 20)
        self.assertEqual(keys, {k for k in en if k.startswith("cb_") or k.endswith("_conf_batch")})
        i18n._CURRENT_LANGUAGE = "en"
        self.assertEqual(cbd.status_of(item("a", duplicate=conf_batch.IN_THIS_LIST))[0], "duplicate: in this list")


class TestRealCore(Dialog):
    """Real conf_batch on real files in a temp folder (conf_batch.py is not faked here)."""

    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_cb_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    def test_mixed_folder(self):
        (self.tmp / "AirVPN_Demo.conf").write_text(conf_text("203.0.113.1"), encoding="utf-8")
        (self.tmp / "wg1.conf").write_text(conf_text("203.0.113.2"), encoding="utf-8")
        (self.tmp / "awg1.conf").write_text(conf_text("203.0.113.3", extra="Jc = 4\nJmin = 40\nJmax = 70"), encoding="utf-8")
        (self.tmp / "broken.conf").write_text("мусор", encoding="utf-8")
        self.dlg.add_paths([str(self.tmp)])
        got = {r.item.name: cbd.type_title(r.item) for r in self.dlg.rows}
        self.assertEqual(got, {"AirVPN_Demo": "AirVPN", "wg1": "WireGuard", "awg1": "AmneziaWG", "broken": ""})
        self.assertEqual(len(self.dlg.chosen()), 3)
        self.dlg.add_paths([str(self.tmp / "wg1.conf")])
        self.assertEqual(self.dlg.rows[-1].status_text, "дубликат: в этом списке")
        self.assertEqual(len(self.dlg.chosen()), 3)


class TestRealDrop(unittest.TestCase):
    """The real win_files hook on the window (alpha 0, click-through), WM_DROPFILES posted by hand: what Explorer sends."""

    def post_drop(self, hwnd, path):
        names = (path + "\0\0").encode("utf-16-le")
        k32, u32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalAlloc.argtypes = (ctypes.c_uint, ctypes.c_size_t)
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = (ctypes.c_void_p,)
        k32.GlobalUnlock.argtypes = (ctypes.c_void_p,)
        u32.PostMessageW.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)
        block = k32.GlobalAlloc(0x0042, 20 + len(names))        # GHND
        ptr = k32.GlobalLock(block)
        ctypes.memmove(ptr, (20).to_bytes(4, "little") + bytes(12) + (1).to_bytes(4, "little") + names, 20 + len(names))
        k32.GlobalUnlock(block)
        self.assertTrue(u32.PostMessageW(hwnd, win_files.WM_DROPFILES, block, 0))

    def test_dropped_file_reaches_the_list(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import ui_shot
        tmp = Path(tempfile.mkdtemp(prefix="v2s_cb_"))
        conf = tmp / "Дроп.conf"
        conf.write_text(conf_text(), encoding="utf-8")
        root = tk.Tk()
        root.withdraw()
        root.transient = lambda *a, **k: None
        with mock.patch.object(tk, "Toplevel", lambda *a, **k: root):
            dlg = cbd.ConfBatchDialog(root, lambda items: None, scale=1.0, show=False)
        try:
            hwnd = ui_shot.show_invisible(root, 700, 500)
            dlg.enable_drop()
            self.post_drop(hwnd, str(conf))
            with mock.patch.object(dlg, "flash") as flash:
                ui_shot.settle(root, 20)
            self.assertEqual([r.item.name for r in dlg.rows], ["Дроп"])
            flash.assert_called_once()
        finally:
            dlg._disable_drop()
            dlg._disable_drop = None
            root.update_idletasks()
            root.destroy()
            shutil.rmtree(tmp, ignore_errors=True)


class TestApp(unittest.TestCase):
    """The real VlessApp in a sandbox; the window stays withdrawn."""

    @classmethod
    def setUpClass(cls):
        cls.sb = Sandbox(language="ru", count=4)
        cls.app = cls.sb.app
        cls.app.withdraw()
        cls.gui = cls.sb.gui

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()

    def setUp(self):
        self.base = list(self.app.instances)
        self.chrome = mock.patch.object(self.app, "_ensure_chrome_instances").start()
        self.free = mock.patch.object(self.gui, "is_port_free", return_value=True).start()
        self.save = mock.patch.object(self.app, "save_all", wraps=self.app.save_all).start()
        self.log = mock.patch.object(self.app, "_log").start()

    def tearDown(self):
        mock.patch.stopall()
        dlg = getattr(self.app, "_conf_batch_dialog", None)
        if dlg is not None and dlg.alive():
            dlg.cancel()
        self.app.instances[:] = self.base
        self.app.save_all()

    def items(self, *hosts):
        out = []
        for host in hosts:
            out += conf_batch.read_text(f"# name = {host}\n" + conf_text(host, extra="Jc = 4\nJmin = 40\nJmax = 70"
                                                                         if host.endswith(".3") else ""))
        return out

    def test_created_like_a_manual_proxy_and_not_started(self):
        created = self.app.add_conf_batch(self.items("203.0.113.1", "203.0.113.3"))
        self.assertEqual(len(created), 2)
        self.assertEqual(len(self.app.instances), len(self.base) + 2)
        for inst in created:
            self.assertFalse(inst.running)
            self.assertFalse(inst.is_system_proxy())
            self.assertFalse(inst.is_work_proxy())
            self.assertFalse(inst.cfg["killswitch"])
            self.assertNotIn("subscription", inst.cfg)
            self.assertNotIn("groups", inst.cfg)
            self.assertTrue(inst.cfg["sid"].startswith("Proxy-"))
        self.assertEqual(self.sb.start_attempts, [])
        self.assertEqual([self.app._node_dict(i)["proto"] for i in created], ["wireguard", "amneziawg"])
        self.assertEqual(type(parse_proxy_url(created[0].cfg["url"], strict=False)).__name__, "WireGuardServer")
        self.assertEqual(type(parse_proxy_url(created[1].cfg["url"], strict=False)).__name__, "AmneziaWGServer")
        self.assertIn("AmneziaWG", created[1]._format_amneziawg_summary())
        self.assertIn("WireGuard", created[0]._format_wireguard_summary())

    def test_one_save_all_ports_at_once_and_a_summary_without_secrets(self):
        created = self.app.add_conf_batch(self.items("203.0.113.1", "203.0.113.2", "203.0.113.4"))
        self.save.assert_called_once()
        ports = [int(i.get_listen()[1]) for i in created]
        self.assertEqual(len(set(ports)), 3)
        self.assertFalse(set(ports) & {int(i.get_listen()[1]) for i in self.base})
        self.chrome.assert_called_once_with(ports)
        line = self.log.call_args.args[0]
        self.assertIn("добавлено 3", line)
        self.assertNotIn(KEY, line)
        saved = json.loads(self.gui.INSTANCES_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(saved), len(self.base) + 3)

    def test_order_follows_the_last_proxy(self):
        top = max(i.get_order() for i in self.base)
        created = self.app.add_conf_batch(self.items("203.0.113.1", "203.0.113.2"))
        self.assertEqual([i.get_order() for i in created], [int(top) + 1, int(top) + 2])
        self.assertEqual(self.app.instances[-2:], created)

    def test_names_become_unique_and_the_link_follows(self):
        items = self.items("203.0.113.1", "203.0.113.2")
        items[0].name = self.base[1].get_display_name()
        items[1].name = "Свой сервер"
        created = self.app.add_conf_batch(items)
        self.assertEqual(created[0].cfg["name"], f"{self.base[1].get_display_name()} (2)")
        self.assertEqual(parse_proxy_url(created[1].cfg["url"], strict=False).remark, "Свой сервер")

    def test_ipv6_server_stays_a_working_link(self):
        created = self.app.add_conf_batch(conf_batch.read_text(conf_text("[2001:db8::1]")))
        self.assertEqual(parse_proxy_url(created[0].cfg["url"], strict=False).address, "2001:db8::1")

    def test_flags_stay_off_on_special_ports_and_names(self):
        items = self.items("203.0.113.1", "203.0.113.2")
        items[1].name = "my worproxy"
        with mock.patch.object(self.gui.subscriptions, "allocate_ports", return_value=[1015, 1030]):
            created = self.app.add_conf_batch(items)
        self.assertFalse(created[0].is_system_proxy())
        self.assertFalse(created[1].is_work_proxy())

    def test_template_flags_are_not_inherited(self):
        template = {"url": "", "listen": "127.0.0.1:1081", "system_proxy": True, "groups": ["g_all"], "killswitch": True}
        with mock.patch.object(self.gui, "load_base_config", return_value=template):
            created = self.app.add_conf_batch(self.items("203.0.113.1"))
        self.assertFalse(created[0].is_system_proxy())
        self.assertNotIn("groups", created[0].cfg)
        self.assertFalse(created[0].cfg["killswitch"])

    def test_no_ports_falls_back_to_a_free_port_each(self):
        with mock.patch.object(self.gui.subscriptions, "allocate_ports",
                               side_effect=self.gui.subscriptions.SubscriptionError("no_ports", "2")):
            created = self.app.add_conf_batch(self.items("203.0.113.1", "203.0.113.2"))
        self.assertEqual(len({i.get_listen()[1] for i in created}), 2)

    def test_joins_the_shown_workspace(self):
        with mock.patch.object(self.gui.proxy_watcher, "scope_ws", return_value={"id": "ws1"}), \
                mock.patch.object(self.gui.workspaces, "set_proxy") as put:
            created = self.app.add_conf_batch(self.items("203.0.113.1", "203.0.113.2"))
        self.assertEqual([c.args[0] for c in put.call_args_list], [i.cfg for i in created])

    def test_broken_items_are_skipped_and_nothing_chosen_saves_nothing(self):
        self.assertEqual(self.app.add_conf_batch([item("b", error="битый файл")]), [])
        self.save.assert_not_called()

    def test_one_window_per_application(self):
        with mock.patch("conf_batch_dialog.ConfBatchDialog.show"), \
                mock.patch("conf_batch_dialog.ConfBatchDialog.raise_window") as lift:
            first = self.app.open_conf_batch_dialog()
            second = self.app.open_conf_batch_dialog()
            self.assertIs(first, second)
            lift.assert_called_once()
            first.cancel()
            third = self.app.open_conf_batch_dialog()
            self.assertIsNot(first, third)

    def test_window_to_proxies(self):
        with mock.patch("conf_batch_dialog.ConfBatchDialog.show"):
            dlg = self.app.open_conf_batch_dialog()
        dlg.add_text(conf_text("203.0.113.1"))
        dlg.add_text(conf_text("203.0.113.1"))
        self.assertEqual(len(dlg.chosen()), 1)
        dlg.confirm()
        self.assertFalse(dlg.alive())
        self.assertEqual(len(self.app.instances), len(self.base) + 1)
        with mock.patch("conf_batch_dialog.ConfBatchDialog.show"):
            again = self.app.open_conf_batch_dialog()
        again.add_text(conf_text("203.0.113.1"))    # now it exists
        self.assertEqual(again.rows[0].item.duplicate, self.app.instances[-1].get_display_name())
        self.assertEqual(again.chosen(), [])

    def test_header_button(self):
        self.assertEqual(self.app.add_conf_btn.cget("text").strip(), "📦 Пакет .conf")
        slaves = self.app.top_bar.pack_slaves()
        self.assertEqual(slaves.index(self.app.add_conf_btn), slaves.index(self.app.add_proxy_btn) + 1)
        with mock.patch.object(self.app, "open_conf_batch_dialog") as op:
            self.app.add_conf_btn.configure(command=self.app.open_conf_batch_dialog)
            self.app.add_conf_btn.invoke()
        op.assert_called_once()


class TestHeaderFits(unittest.TestCase):
    """The header at the narrow widths, measured at alpha 0: nothing clipped or squeezed."""

    def test_narrow_widths_both_languages(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import responsive
        import ui_shot
        sb = Sandbox(language="ru", count=6)
        try:
            app = sb.app
            app.withdraw()
            s = float(app.winfo_fpixels("1i")) / 96.0
            ui_shot.show_invisible(app, int(1280 * s), int(800 * s))
            for lang in ("ru", "en"):
                app._apply_language(lang)
                for width, height in (responsive.MIN_SIZE, (699, 900), (899, 900), (1280, 800)):
                    with self.subTest(lang=lang, width=width):
                        app.geometry(f"{int(width * s)}x{int(height * s)}+0+0")
                        app.attributes("-alpha", 0.0)
                        ui_shot.settle(app, 12)
                        app._relayout()
                        ui_shot.settle(app, 6)
                        self.assertEqual(audit(app.top_bar), [])
                        self.assertTrue(app.add_conf_btn.winfo_ismapped())
                # a new release is out: one more button in the same row
                app.btn_update_version.config(text="⬆ Обновить версию 9.9.9")
                app.btn_update_version.pack(side=tk.RIGHT, padx=(0, 6), pady=8, after=app.restart_container)
                for width, height in ((699, 900), (899, 900), responsive.MIN_SIZE):
                    with self.subTest(lang=lang, width=width, update=True):
                        app.geometry(f"{int(width * s)}x{int(height * s)}+0+0")
                        app.attributes("-alpha", 0.0)
                        ui_shot.settle(app, 12)
                        app._relayout()
                        ui_shot.settle(app, 6)
                        if width == responsive.MIN_SIZE[0]:     # the row overflows here even without this button
                            self.assertFalse(app.add_conf_btn.winfo_ismapped())
                        else:
                            self.assertEqual(audit(app.top_bar), [])
                            self.assertTrue(app.add_conf_btn.winfo_ismapped())
                app.btn_update_version.pack_forget()
                app.geometry(f"{int(1280 * s)}x{int(800 * s)}+0+0")
                app.attributes("-alpha", 0.0)
                ui_shot.settle(app, 12)
                app._relayout()
                ui_shot.settle(app, 6)
                slaves = app.top_bar.pack_slaves()      # back in its place after being hidden
                self.assertEqual(slaves.index(app.add_conf_btn), slaves.index(app.add_proxy_btn) + 1)
        finally:
            sb.close()


if __name__ == "__main__":
    unittest.main()
