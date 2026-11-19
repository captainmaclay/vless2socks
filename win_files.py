"""Файлы из Проводника в окне Tk: перетаскивание (WM_DROPFILES) и "Копировать" (CF_HDROP в буфере).

Только ctypes, без новых зависимостей. Вне Windows функции ничего не делают.

Оконная процедура не вызывает tkinter вообще, даже after_idle. Она выполняется внутри Tcl_DoOneEvent из
mainloop; любой вызов Tcl отсюда обнуляет у _tkinter состояние потока (tcl_tstate), и следующий питоновский
обратный вызов в том же Tcl_DoOneEvent роняет процесс: "Fatal Python error: PyEval_RestoreThread".
Поэтому процедура только кладёт пути в очередь, а её разбирает таймер Tk: оттуда after_idle уже безопасен.
"""

from __future__ import annotations

import atexit
import collections
import ctypes
import logging
import struct
import sys
import time
from typing import Callable

IS_WINDOWS = sys.platform == "win32"

log = logging.getLogger(__name__)

WM_COPYDATA = 0x004A
WM_COPYGLOBALDATA = 0x0049
WM_DROPFILES = 0x0233
CF_HDROP = 15
GWLP_WNDPROC = -4
MSGFLT_ALLOW = 1
#: Как часто таймер Tk забирает пути из очереди и проверяет, не сменилась ли внешняя рамка окна.
POLL_MS = 250   # 19.11.2026 (CPU): was 100 ms
#: Буфер обмена занят другой программой: столько попыток и столько секунд между ними.
CLIPBOARD_TRIES = 3
CLIPBOARD_WAIT = 0.03

_DROPFILES_SIZE = 20                  # DWORD pFiles, POINT pt, BOOL fNC, BOOL fWide

if IS_WINDOWS:
    from ctypes import c_int, c_size_t, c_ssize_t, c_uint, c_void_p, c_wchar_p

    LRESULT = c_ssize_t               # LONG_PTR: на 64 битах c_long обрезал бы значение
    WPARAM = c_size_t
    LPARAM = c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, c_void_p, c_uint, WPARAM, LPARAM)

    # Свои экземпляры WinDLL: argtypes живут в объекте функции, а ctypes.windll.user32 общий на весь процесс.
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    # В 32-битной user32 нет ...Ptr: там это макросы над SetWindowLongW.
    _SET_LONG = "SetWindowLongPtrW" if ctypes.sizeof(c_void_p) == 8 else "SetWindowLongW"
    _GET_LONG = "GetWindowLongPtrW" if ctypes.sizeof(c_void_p) == 8 else "GetWindowLongW"

    def _declare(lib, name, restype, *argtypes):
        func = getattr(lib, name)
        func.restype = restype
        func.argtypes = argtypes

    _declare(_user32, _SET_LONG, c_void_p, c_void_p, c_int, c_void_p)
    _declare(_user32, _GET_LONG, c_void_p, c_void_p, c_int)
    _declare(_user32, "CallWindowProcW", LRESULT, c_void_p, c_void_p, c_uint, WPARAM, LPARAM)
    _declare(_user32, "GetParent", c_void_p, c_void_p)
    _declare(_user32, "IsWindow", c_int, c_void_p)
    _declare(_user32, "ChangeWindowMessageFilterEx", c_int, c_void_p, c_uint, c_uint, c_void_p)
    _declare(_user32, "OpenClipboard", c_int, c_void_p)
    _declare(_user32, "CloseClipboard", c_int)
    _declare(_user32, "IsClipboardFormatAvailable", c_int, c_uint)
    _declare(_user32, "GetClipboardData", c_void_p, c_uint)
    _declare(_shell32, "DragAcceptFiles", None, c_void_p, c_int)
    _declare(_shell32, "DragQueryFileW", c_uint, c_void_p, c_uint, c_wchar_p, c_uint)
    _declare(_shell32, "DragFinish", None, c_void_p)
    _declare(_shell32, "IsUserAnAdmin", c_int)


def parse_hdrop(hdrop_bytes) -> list[str]:
    """Пути из блока DROPFILES (содержимое CF_HDROP). Битый блок - пустой список или то, что успели прочитать."""
    try:
        data = bytes(hdrop_bytes)
    except (TypeError, ValueError):
        return []
    if len(data) < _DROPFILES_SIZE:
        return []
    offset, _x, _y, _nc, wide = struct.unpack_from("<IiiII", data)
    if offset < _DROPFILES_SIZE or offset >= len(data):
        return []
    body = data[offset:]
    if wide:
        names = body.decode("utf-16-le", errors="ignore").split("\0")
    else:
        encoding = "mbcs" if IS_WINDOWS else "latin-1"
        names = [part.decode(encoding, errors="replace") for part in body.split(b"\0")]
    files = []
    for name in names:
        if not name:                  # двойной ноль: конец списка
            break
        files.append(name)
    return files


def _query_files(hdrop) -> list[str]:
    """Пути из описателя HDROP."""
    count = _shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
    files = []
    for index in range(count):
        length = _shell32.DragQueryFileW(hdrop, index, None, 0)
        buffer = ctypes.create_unicode_buffer(length + 1)
        if _shell32.DragQueryFileW(hdrop, index, buffer, length + 1):
            files.append(buffer.value)
    return files


def _allow_messages(hwnd) -> None:
    """Окно с повышенными правами: Проводник без них сквозь UIPI файл не бросит, если не разрешить сообщения."""
    try:
        if _shell32.IsUserAnAdmin():
            for message in (WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA):
                _user32.ChangeWindowMessageFilterEx(hwnd, message, MSGFLT_ALLOW, None)
    except Exception:
        log.exception("ChangeWindowMessageFilterEx")


class _DropHook:
    """Приём файлов одним окном верхнего уровня. Живёт до <Destroy> окна; enable/disable можно повторять."""

    def __init__(self, top):
        self.top = top
        self.inner = top.winfo_id()
        self.hwnd = None              # внешняя рамка, на которой стоит наша процедура
        self.old_proc = None
        self.on_files = None
        self.timer = None
        self.queue = collections.deque()
        self.proc = WNDPROC(self._wndproc)
        # Держим до конца процесса: процедура может быть в стеке, когда окно закрывается из неё же.
        _kept_procs.append(self.proc)
        self.proc_address = ctypes.cast(self.proc, c_void_p).value
        top.bind("<Map>", self._on_map, add="+")
        top.bind("<Destroy>", self._on_destroy, add="+")

    def _wndproc(self, hwnd, message, wparam, lparam):
        # Здесь нельзя вызывать tkinter (см. начало файла), а исключение не должно уйти в Windows.
        if message == WM_DROPFILES:
            files = []
            try:
                files = _query_files(wparam)
            except Exception:
                pass
            try:
                _shell32.DragFinish(wparam)
            except Exception:
                pass
            if files and self.on_files is not None:
                self.queue.append(files)
            return 0
        try:
            return _user32.CallWindowProcW(self.old_proc, hwnd, message, wparam, lparam)
        except Exception:
            return 0

    def enable(self, on_files) -> None:
        self.on_files = on_files
        self._sync()
        if self.timer is None:
            self.timer = self.top.after(POLL_MS, self._tick)

    def disable(self) -> None:
        self.on_files = None
        self.queue.clear()
        if self.timer is not None:
            try:
                self.top.after_cancel(self.timer)
            except Exception:
                pass
            self.timer = None
        self._unhook()

    def _sync(self) -> None:
        """Поставить процедуру на текущую рамку. У окна, ещё не показанного, рамки нет: GetParent вернёт 0.
        Tk может и заменить рамку (overrideredirect, -toolwindow): тогда уходим на новую."""
        frame = _user32.GetParent(self.inner) or None
        if frame == self.hwnd:
            return
        self._unhook()
        if frame is None:
            return
        _allow_messages(frame)
        self.old_proc = getattr(_user32, _SET_LONG)(frame, GWLP_WNDPROC, self.proc_address)
        if self.old_proc:
            self.hwnd = frame
            _shell32.DragAcceptFiles(frame, True)

    def _unhook(self) -> None:
        hwnd, self.hwnd = self.hwnd, None
        if hwnd is None or not _user32.IsWindow(hwnd):
            return
        _shell32.DragAcceptFiles(hwnd, False)
        # Если поверх нас встал кто-то ещё, снимать нельзя: оборвём его цепочку. Тогда остаёмся
        # прозрачной прослойкой: прочие сообщения уходят в old_proc, файлы никому не передаются.
        if getattr(_user32, _GET_LONG)(hwnd, GWLP_WNDPROC) == self.proc_address:
            getattr(_user32, _SET_LONG)(hwnd, GWLP_WNDPROC, self.old_proc)

    def _tick(self) -> None:
        self.timer = None
        if self.on_files is None:
            return
        try:
            self._sync()
            while self.queue:
                self.top.after_idle(self._deliver, self.queue.popleft())
            self.timer = self.top.after(POLL_MS, self._tick)
        except Exception:
            log.exception("приём файлов остановлен")

    def _deliver(self, files) -> None:
        on_files = self.on_files
        if on_files is None:
            return
        try:
            on_files(files)
        except Exception:
            log.exception("on_files")

    def _on_map(self, event) -> None:
        if event.widget is self.top and self.on_files is not None:
            self._sync()

    def _on_destroy(self, event) -> None:
        if event.widget is self.top:  # привязка на окне срабатывает и для всех его потомков
            self.disable()
            _hooks.pop(self.inner, None)


_hooks: dict[int, _DropHook] = {}
_kept_procs: list = []


def _unhook_all() -> None:
    """На выходе из Python окно может быть ещё живо, а процедура на Python вызывать уже нельзя."""
    for hook in list(_hooks.values()):
        try:
            hook._unhook()
        except Exception:
            pass


if IS_WINDOWS:
    atexit.register(_unhook_all)


def enable_drop(widget, on_files) -> Callable[[], None]:
    """Окно виджета принимает файлы: on_files(list[str]) вызывается из цикла Tk через after_idle.

    Возвращает функцию отключения (её можно вызывать сколько угодно раз). Отключение также при <Destroy>
    окна. Повторный вызов для того же окна заменяет on_files.
    """
    if not IS_WINDOWS:
        return lambda: None
    top = widget.winfo_toplevel()
    hook = _hooks.get(top.winfo_id())
    if hook is None:
        hook = _hooks[top.winfo_id()] = _DropHook(top)
    hook.enable(on_files)
    return hook.disable


def clipboard_files() -> list[str]:
    """Файлы, скопированные в Проводнике. Буфер только читается. Буфер занят или файлов нет - []."""
    if not IS_WINDOWS:
        return []
    for attempt in range(CLIPBOARD_TRIES):
        if _user32.OpenClipboard(None):
            break
        if attempt + 1 < CLIPBOARD_TRIES:
            time.sleep(CLIPBOARD_WAIT)
    else:
        return []
    try:
        if not _user32.IsClipboardFormatAvailable(CF_HDROP):
            return []
        hdrop = _user32.GetClipboardData(CF_HDROP)
        return _query_files(hdrop) if hdrop else []
    except Exception:
        return []
    finally:
        _user32.CloseClipboard()
