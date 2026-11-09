"""win_files: приём файлов окном Tk и файлы из буфера обмена.

Настоящий буфер обмена не трогаем: слой ctypes подменён. Окна невидимые и без фокуса: alpha 0, -disabled,
overrideredirect, без deiconify (он поднимает окно и забирает фокус).
"""

import ctypes
import gc
import os
import struct
import subprocess
import sys
import textwrap
import time
import tkinter as tk
import unittest
from ctypes import c_int, c_size_t, c_ssize_t, c_uint, c_void_p
from pathlib import Path
from unittest import mock

import win_files

WINDOWS = sys.platform == "win32"
FILES = [r"C:\Папка с пробелами\AirVPN конфиг 1.conf", r"D:\тест\второй файл.conf", r"C:\plain\a.conf"]
HEADER = "<IiiII"


def dropfiles(files, wide=True) -> bytes:
    """Блок DROPFILES: шапка 20 байт, пути через ноль, в конце ещё ноль."""
    encoding = "utf-16-le" if wide else "mbcs"
    zero = b"\0\0" if wide else b"\0"
    body = b"".join(f.encode(encoding) + zero for f in files) + zero
    return struct.pack(HEADER, 20, 0, 0, 0, 1 if wide else 0) + body


class ParseHdrop(unittest.TestCase):
    def test_wide(self):
        self.assertEqual(FILES, win_files.parse_hdrop(dropfiles(FILES)))

    @unittest.skipUnless(WINDOWS, "кодировка mbcs")
    def test_ansi(self):
        self.assertEqual([r"C:\a b\c.conf"], win_files.parse_hdrop(dropfiles([r"C:\a b\c.conf"], wide=False)))

    def test_offset_from_the_header(self):
        block = dropfiles(FILES)
        moved = struct.pack(HEADER, 28, 0, 0, 0, 1) + b"\xff" * 8 + block[20:]
        self.assertEqual(FILES, win_files.parse_hdrop(moved))

    def test_no_final_terminator(self):
        block = struct.pack(HEADER, 20, 0, 0, 0, 1) + "a.conf".encode("utf-16-le")
        self.assertEqual(["a.conf"], win_files.parse_hdrop(block))

    def test_bad_blocks(self):
        self.assertEqual([], win_files.parse_hdrop(b""))
        self.assertEqual([], win_files.parse_hdrop(b"short"))
        self.assertEqual([], win_files.parse_hdrop(None))
        self.assertEqual([], win_files.parse_hdrop(struct.pack(HEADER, 4000, 0, 0, 0, 1) + b"\0\0"))
        self.assertEqual([], win_files.parse_hdrop(struct.pack(HEADER, 3, 0, 0, 0, 1) + b"\0\0"))
        self.assertEqual([], win_files.parse_hdrop(struct.pack(HEADER, 20, 0, 0, 0, 1) + b"\0\0\0\0"))


class OffWindows(unittest.TestCase):
    def test_stubs(self):
        widget = mock.MagicMock()
        with mock.patch.object(win_files, "IS_WINDOWS", False):
            self.assertEqual([], win_files.clipboard_files())
            disable = win_files.enable_drop(widget, lambda files: None)
            disable()
            disable()
        self.assertEqual([], widget.mock_calls)


class _FakeShell:
    def __init__(self, files):
        self.files = files

    def DragQueryFileW(self, hdrop, index, buffer, size):
        if index == 0xFFFFFFFF:
            return len(self.files)
        name = self.files[index]
        if buffer is not None:
            buffer.value = name
        return len(name)


@unittest.skipUnless(WINDOWS, "только Windows")
class Clipboard(unittest.TestCase):
    """Только подменённый слой ctypes: настоящий буфер обмена пользователя тест не открывает."""

    def run_with(self, files=(), opens=(1,), available=1, data=1234):
        user = mock.MagicMock()
        user.OpenClipboard.side_effect = list(opens)
        user.IsClipboardFormatAvailable.return_value = available
        user.GetClipboardData.return_value = data
        with mock.patch.object(win_files, "_user32", user), \
                mock.patch.object(win_files, "_shell32", _FakeShell(list(files))), \
                mock.patch.object(win_files.time, "sleep"):
            return win_files.clipboard_files(), user

    def test_files(self):
        got, user = self.run_with(FILES)
        self.assertEqual(FILES, got)
        user.OpenClipboard.assert_called_once_with(None)
        user.IsClipboardFormatAvailable.assert_called_once_with(win_files.CF_HDROP)
        user.GetClipboardData.assert_called_once_with(win_files.CF_HDROP)
        user.CloseClipboard.assert_called_once_with()

    def test_busy_then_free(self):
        got, user = self.run_with(FILES, opens=(0, 0, 1))
        self.assertEqual(FILES, got)
        self.assertEqual(3, user.OpenClipboard.call_count)
        user.CloseClipboard.assert_called_once_with()

    def test_busy_for_good(self):
        got, user = self.run_with(FILES, opens=(0, 0, 0))
        self.assertEqual([], got)
        user.CloseClipboard.assert_not_called()

    def test_no_files_on_the_clipboard(self):
        got, user = self.run_with(available=0)
        self.assertEqual([], got)
        user.GetClipboardData.assert_not_called()
        user.CloseClipboard.assert_called_once_with()

    def test_no_handle(self):
        got, user = self.run_with(data=None)
        self.assertEqual([], got)
        user.CloseClipboard.assert_called_once_with()

    def test_failure_still_closes(self):
        user = mock.MagicMock()
        user.OpenClipboard.return_value = 1
        user.GetClipboardData.side_effect = OSError("сбой")
        with mock.patch.object(win_files, "_user32", user):
            self.assertEqual([], win_files.clipboard_files())
        user.CloseClipboard.assert_called_once_with()


@unittest.skipUnless(WINDOWS, "только Windows")
class Declarations(unittest.TestCase):
    def test_pointers_are_not_truncated(self):
        self.assertEqual(8, ctypes.sizeof(c_void_p))    # сборка программы 64-битная
        set_long = win_files._user32.SetWindowLongPtrW
        self.assertIs(c_void_p, set_long.restype)
        self.assertEqual((c_void_p, c_int, c_void_p), tuple(set_long.argtypes))
        self.assertIs(win_files.LRESULT, win_files._user32.CallWindowProcW.restype)
        self.assertEqual(8, ctypes.sizeof(win_files.LRESULT))
        self.assertIs(c_void_p, win_files._user32.GetClipboardData.restype)
        self.assertIs(c_void_p, win_files._user32.GetParent.restype)
        self.assertIs(c_void_p, win_files._shell32.DragQueryFileW.argtypes[0])


def _send_api():
    """Свои экземпляры библиотек: только для самого теста."""
    user = ctypes.WinDLL("user32")
    kernel = ctypes.WinDLL("kernel32")
    user.SendMessageW.argtypes = [c_void_p, c_uint, c_size_t, c_ssize_t]
    user.SendMessageW.restype = c_ssize_t
    user.GetForegroundWindow.restype = c_void_p
    user.GetWindowLongPtrW.argtypes = [c_void_p, c_int]
    user.GetWindowLongPtrW.restype = c_void_p
    user.IsWindow.argtypes = [c_void_p]
    kernel.GlobalAlloc.argtypes = [c_uint, c_size_t]
    kernel.GlobalAlloc.restype = c_void_p
    kernel.GlobalLock.argtypes = [c_void_p]
    kernel.GlobalLock.restype = c_void_p
    kernel.GlobalUnlock.argtypes = [c_void_p]
    return user, kernel


def global_block(kernel, data: bytes):
    """Описатель HDROP: блок GlobalAlloc. Освобождает его получатель (DragFinish)."""
    handle = kernel.GlobalAlloc(0x0042, len(data))      # GMEM_MOVEABLE | GMEM_ZEROINIT
    pointer = kernel.GlobalLock(handle)
    ctypes.memmove(pointer, data, len(data))
    kernel.GlobalUnlock(handle)
    return handle


@unittest.skipUnless(WINDOWS, "только Windows")
class RealDrop(unittest.TestCase):
    """Настоящий путь: WM_DROPFILES в окно Tk, оконная процедура, DragQueryFileW, таймер Tk, on_files."""

    def setUp(self):
        self.user, self.kernel = _send_api()
        self.foreground = self.user.GetForegroundWindow()
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-alpha", 0)
        self.root.attributes("-disabled", True)
        self.root.geometry("1x1+0+0")
        self.got = []

    def tearDown(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self.root = None
        gc.collect()

    def show(self):
        self.root.update()

    def frame(self):
        return win_files._user32.GetParent(self.root.winfo_id())

    def hook(self):
        return win_files._hooks[self.root.winfo_id()]

    def drop(self, files=None):
        handle = global_block(self.kernel, dropfiles(FILES if files is None else files))
        self.assertEqual(0, self.user.SendMessageW(self.frame(), win_files.WM_DROPFILES, handle, 0))

    def pump(self, until=None, ticks=8):
        """Цикл Tk на несколько срабатываний таймера: until() вышло - сразу стоп."""
        deadline = time.monotonic() + ticks * win_files.POLL_MS / 1000
        while time.monotonic() < deadline and not (until and until()):
            self.root.update()
            time.sleep(0.005)

    def test_drop_reaches_on_files_with_cyrillic_and_spaces(self):
        self.show()
        win_files.enable_drop(self.root, self.got.append)
        self.drop()
        self.assertEqual([], self.got)              # из оконной процедуры напрямую не вызывается
        self.pump(lambda: self.got)
        self.assertEqual([FILES], self.got)

    def test_window_stays_out_of_the_way(self):
        self.show()
        win_files.enable_drop(self.root, self.got.append)
        self.pump(ticks=2)
        self.assertNotEqual(self.frame(), self.user.GetForegroundWindow())

    def test_accepts_files_flag(self):
        self.show()
        disable = win_files.enable_drop(self.root, self.got.append)
        WS_EX_ACCEPTFILES, GWL_EXSTYLE = 0x10, -20
        self.assertTrue(self.user.GetWindowLongPtrW(self.frame(), GWL_EXSTYLE) & WS_EX_ACCEPTFILES)
        disable()
        self.assertFalse(self.user.GetWindowLongPtrW(self.frame(), GWL_EXSTYLE) & WS_EX_ACCEPTFILES)

    def test_window_not_shown_yet_binds_on_map(self):
        self.assertFalse(self.frame())
        win_files.enable_drop(self.root, self.got.append)
        self.assertIsNone(self.hook().hwnd)
        self.show()
        self.assertEqual(self.frame(), self.hook().hwnd)
        self.drop()
        self.pump(lambda: self.got)
        self.assertEqual([FILES], self.got)

    def test_child_widget_uses_the_top_level_window(self):
        self.show()
        child = tk.Frame(self.root)
        child.pack()
        self.root.update()
        win_files.enable_drop(child, self.got.append)
        self.drop()
        self.pump(lambda: self.got)
        self.assertEqual([FILES], self.got)

    def test_exception_in_on_files_stays_inside(self):
        self.show()

        def boom(files):
            self.got.append(files)
            raise RuntimeError("сбой обработчика")

        win_files.enable_drop(self.root, boom)
        with self.assertLogs("win_files", "ERROR"):
            self.drop()
            self.pump(lambda: self.got)
        self.drop()
        self.pump(lambda: len(self.got) == 2)
        self.assertEqual(2, len(self.got))

    def test_other_messages_still_reach_tk(self):
        self.show()
        win_files.enable_drop(self.root, self.got.append)
        WM_GETTEXTLENGTH = 0x000E
        before = self.root.title()
        self.assertEqual(len(before), self.user.SendMessageW(self.frame(), WM_GETTEXTLENGTH, 0, 0))

    def test_disable_restores_the_old_procedure(self):
        self.show()
        before = self.user.GetWindowLongPtrW(self.frame(), win_files.GWLP_WNDPROC)
        disable = win_files.enable_drop(self.root, self.got.append)
        self.assertNotEqual(before, self.user.GetWindowLongPtrW(self.frame(), win_files.GWLP_WNDPROC))
        disable()
        disable()
        self.assertEqual(before, self.user.GetWindowLongPtrW(self.frame(), win_files.GWLP_WNDPROC))

    def test_repeat_enable_replaces_the_handler(self):
        self.show()
        before = self.user.GetWindowLongPtrW(self.frame(), win_files.GWLP_WNDPROC)
        other = []
        win_files.enable_drop(self.root, other.append)
        disable = win_files.enable_drop(self.root, self.got.append)
        self.drop()
        self.pump(lambda: self.got)
        self.assertEqual(([FILES], []), (self.got, other))
        disable()
        self.assertEqual(before, self.user.GetWindowLongPtrW(self.frame(), win_files.GWLP_WNDPROC))

    def test_enable_after_disable(self):
        self.show()
        win_files.enable_drop(self.root, self.got.append)()
        win_files.enable_drop(self.root, self.got.append)
        self.drop()
        self.pump(lambda: self.got)
        self.assertEqual([FILES], self.got)

    def test_destroy_disables(self):
        self.show()
        disable = win_files.enable_drop(self.root, self.got.append)
        key = self.root.winfo_id()
        hook = win_files._hooks[key]
        frame = self.frame()
        self.root.destroy()
        self.assertNotIn(key, win_files._hooks)
        self.assertIsNone(hook.hwnd)
        self.assertFalse(self.user.IsWindow(frame))
        disable()

    def test_child_destroy_does_not_disable(self):
        self.show()
        child = tk.Frame(self.root)
        child.pack()
        self.root.update()
        win_files.enable_drop(self.root, self.got.append)
        child.destroy()
        self.root.update()
        self.drop()
        self.pump(lambda: self.got)
        self.assertEqual([FILES], self.got)

    def test_new_frame_is_picked_up(self):
        self.show()
        win_files.enable_drop(self.root, self.got.append)
        old = self.frame()
        self.root.overrideredirect(False)           # Tk пересоздаёт рамку
        self.root.update()
        self.pump(lambda: self.hook().hwnd == self.frame() and self.frame() != old)
        self.assertNotEqual(old, self.frame())
        self.assertEqual(self.frame(), self.hook().hwnd)
        self.drop()
        self.pump(lambda: self.got)
        self.assertEqual([FILES], self.got)

    def test_elevated_process_opens_the_message_filter(self):
        self.show()
        shell = mock.MagicMock(wraps=win_files._shell32)
        shell.IsUserAnAdmin.return_value = 1
        user = mock.MagicMock(wraps=win_files._user32)
        with mock.patch.object(win_files, "_shell32", shell), mock.patch.object(win_files, "_user32", user):
            win_files._allow_messages(self.frame())
        messages = [c.args[1] for c in user.ChangeWindowMessageFilterEx.call_args_list]
        self.assertEqual([0x0233, 0x004A, 0x0049], messages)

    def test_not_elevated_leaves_the_filter_alone(self):
        shell = mock.MagicMock()
        shell.IsUserAnAdmin.return_value = 0
        user = mock.MagicMock()
        with mock.patch.object(win_files, "_shell32", shell), mock.patch.object(win_files, "_user32", user):
            win_files._allow_messages(1)
        user.ChangeWindowMessageFilterEx.assert_not_called()


MAINLOOP_SCRIPT = textwrap.dedent(r"""
    import ctypes, struct, sys, tkinter as tk
    from ctypes import c_size_t, c_ssize_t, c_uint, c_void_p
    sys.path.insert(0, sys.argv[1])
    import win_files

    user = ctypes.WinDLL("user32")
    kernel = ctypes.WinDLL("kernel32")
    user.PostMessageW.argtypes = [c_void_p, c_uint, c_size_t, c_ssize_t]
    kernel.GlobalAlloc.argtypes = [c_uint, c_size_t]
    kernel.GlobalAlloc.restype = c_void_p
    kernel.GlobalLock.argtypes = [c_void_p]
    kernel.GlobalLock.restype = c_void_p
    kernel.GlobalUnlock.argtypes = [c_void_p]

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-alpha", 0)
    root.attributes("-disabled", True)
    root.geometry("1x1+0+0")
    root.update()
    frame = win_files._user32.GetParent(root.winfo_id())
    got, chatter = [], [0]
    win_files.enable_drop(root, got.extend)
    block = struct.pack("<IiiII", 20, 0, 0, 0, 1) + "C:\\Папка\\a b.conf".encode("utf-16-le") + b"\0\0\0\0"
    TOTAL = 15

    def post(n=0):
        handle = kernel.GlobalAlloc(0x42, len(block))
        ctypes.memmove(kernel.GlobalLock(handle), block, len(block))
        kernel.GlobalUnlock(handle)
        user.PostMessageW(frame, win_files.WM_DROPFILES, handle, 0)
        if n + 1 < TOTAL:
            root.after(20, post, n + 1)

    def talk():
        # питоновские обратные вызовы рядом с разбором сообщения: на них падал вызов Tcl из оконной процедуры
        chatter[0] += 1
        root.after_idle(lambda: None)
        root.after(1, talk)

    def check(left=100):
        if len(got) >= TOTAL or not left:
            root.quit()
        else:
            root.after(50, check, left - 1)

    root.after(10, post)
    root.after(1, talk)
    root.after(50, check)
    root.mainloop()
    root.destroy()
    print(len(got), got[0] if got else "")
""")


@unittest.skipUnless(WINDOWS, "только Windows")
class DropInsideMainloop(unittest.TestCase):
    """Сообщение из настоящей очереди, разобранное внутри mainloop. Отдельный процесс: ошибка здесь -
    не исключение, а Fatal Python error на весь процесс."""

    def test_no_fatal_error(self):
        repo = str(Path(win_files.__file__).resolve().parent)
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        run = subprocess.run([sys.executable, "-X", "utf8", "-I", "-c", MAINLOOP_SCRIPT, repo],
                             capture_output=True, text=True, encoding="utf-8", timeout=30, env=env,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual("15 C:\\Папка\\a b.conf", run.stdout.strip())


if __name__ == "__main__":
    unittest.main()
