"""Запуск дочерних процессов без всплывающего окна консоли.

На Windows консольная программа, запущенная из процесса без консоли (а GUI и
собранный windowed-exe именно такие), получает свежевыделенную консоль — и
пользователь видит мигающее окно или новую вкладку терминала. Для xray это
особенно заметно: его опрашивают на версию при каждом старте и держат запущенным
всё время работы прокси.

``CREATE_NO_WINDOW`` убирает консоль, а ``STARTUPINFO`` с ``SW_HIDE`` страхует
случай, когда флаг проигнорирован (например, если процесс стартует через
оболочку). На не-Windows возвращается пустой словарь, так что вызов безопасно
раскрывать в любые ``subprocess``-функции и в ``asyncio.create_subprocess_exec``.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any

__all__ = ["no_window_kwargs"]


def _has_console() -> bool:
    """Подключён ли текущий процесс к консоли (в том числе скрытой, без окна).

    GetConsoleWindow() для консоли от CREATE_NO_WINDOW возвращает 0, поэтому
    проверяем через GetConsoleProcessList: >0 значит консоль есть.
    """
    try:
        import ctypes
        buf = (ctypes.c_uint32 * 1)()
        return ctypes.windll.kernel32.GetConsoleProcessList(buf, 1) > 0
    except Exception:
        return False


def no_window_kwargs() -> dict[str, Any]:
    """Аргументы для subprocess, прячущие окно консоли дочернего процесса.

    Если у нас уже есть (скрытая) консоль — например, main.py прокси, запущенный
    GUI с CREATE_NO_WINDOW, — ребёнок наследует её: без флага не создаётся новый
    conhost.exe. Сотни лишних conhost исчерпывали desktop heap, и новые
    консольные процессы падали с 0xc0000142.
    """
    if sys.platform != "win32":
        return {}

    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    if _has_console():
        return {"startupinfo": startupinfo}
    return {
        "creationflags": subprocess.CREATE_NO_WINDOW,
        "startupinfo": startupinfo,
    }
