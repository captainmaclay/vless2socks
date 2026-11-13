"""Windows Power Broadcast Watcher (Sleep / Resume Detection).

Detects system suspend (sleep/hibernate) and resume (wake up) events
via Windows WM_POWERBROADCAST to automatically heal dead sockets,
reconnect VLESS/SOCKS5 proxies, and recover the system tray icon.

Second source - the time gap (13.11.2026): on Modern Standby laptops (S0 Low Power Idle, `powercfg /a`)
Windows does not broadcast PBT_APMRESUME* to windows, so the GUI never saw the wake-up at 09:30 and the
proxies started yesterday (AmneziaWG backends among them) were never restarted. A ticker thread compares
the wall clock between its ticks: the process is frozen while the system sleeps, so a tick that comes
GAP_S later than expected is a resume. Both sources go through one debounce (RESUME_DEBOUNCE_S).
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Callable, Optional

from .logging_setup import get_logger

log = get_logger("vless2socks.power")

WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_APMRESUMESUSPEND = 0x0007

GAP_TICK_S = 5.0          # the ticker period
GAP_S = 45.0              # a tick this much later than GAP_TICK_S = the process was frozen: sleep / hibernate
RESUME_DEBOUNCE_S = 60.0  # one recovery per wake-up, whichever source saw it first


class PowerBroadcastWatcher:
    """Listens for Windows power management events (Sleep / Wakeup)."""

    def __init__(
        self,
        on_resume: Optional[Callable[[], None]] = None,
        on_suspend: Optional[Callable[[], None]] = None,
        *,
        gap_tick_s: float = GAP_TICK_S,
        gap_s: float = GAP_S,
        clock: Callable[[], float] = time.time,
        mono: Callable[[], float] = time.monotonic,
    ) -> None:
        self.on_resume = on_resume
        self.on_suspend = on_suspend
        self._thread: Optional[threading.Thread] = None
        self._gap_thread: Optional[threading.Thread] = None
        self._running = False
        self._hwnd = None
        self.gap_tick_s = gap_tick_s
        self.gap_s = gap_s
        self._clock = clock
        self._mono = mono
        self._stop = threading.Event()
        self._resume_lock = threading.Lock()
        self._last_resume: Optional[float] = None
        self._last_tick: Optional[float] = None

    # ── resume, from either source ──
    def _fire_resume(self, source: str) -> bool:
        """Call on_resume once per wake-up: a second source within RESUME_DEBOUNCE_S is ignored."""
        with self._resume_lock:
            now = self._mono()
            if self._last_resume is not None and now - self._last_resume < RESUME_DEBOUNCE_S:
                log.info(f"⚡ [PowerWatcher] resume seen again ({source}) - recovery already scheduled")
                return False
            self._last_resume = now
        log.info(f"⚡ [PowerWatcher] System resumed from sleep ({source})! Triggering recovery...")
        if self.on_resume:
            try:
                self.on_resume()
            except Exception as e:
                log.warning(f"Error in on_resume handler: {e}")
        return True

    def gap_tick(self) -> bool:
        """One tick of the time-gap detector (public for tests). True - a resume was detected and fired."""
        now = self._clock()
        last, self._last_tick = self._last_tick, now
        if last is None:
            return False
        gap = now - last - self.gap_tick_s
        if gap >= self.gap_s:
            return self._fire_resume(f"time gap {int(gap)} s - Modern Standby / hibernate")
        return False

    def _gap_loop(self) -> None:
        self._last_tick = self._clock()
        while not self._stop.wait(self.gap_tick_s):
            try:
                self.gap_tick()
            except Exception as e:
                log.warning(f"PowerWatcher gap tick error: {e}")

    def start(self) -> None:
        if sys.platform != "win32":
            return
        if self._running:
            return
        self._running = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="PowerWatcherThread", daemon=True)
        self._thread.start()
        self._gap_thread = threading.Thread(target=self._gap_loop, name="PowerWatcherGap", daemon=True)
        self._gap_thread.start()

    def stop(self) -> None:
        self._running = False
        self._stop.set()
        if sys.platform == "win32" and self._hwnd:
            try:
                import ctypes
                ctypes.windll.user32.PostMessageW(self._hwnd, 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                pass

    def _run_loop(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.DefWindowProcW.restype = wintypes.LPARAM

            WNDPROC = ctypes.WINFUNCTYPE(
                wintypes.LPARAM,
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            )

            class WNDCLASS(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HANDLE),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            def wnd_proc(hwnd, msg, wparam, lparam):
                if msg == WM_POWERBROADCAST:
                    if wparam == PBT_APMSUSPEND:
                        log.info("⚡ [PowerWatcher] System is entering sleep / standby...")
                        if self.on_suspend:
                            try:
                                self.on_suspend()
                            except Exception as e:
                                log.warning(f"Error in on_suspend handler: {e}")
                        return 1
                    elif wparam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
                        self._fire_resume(f"WM_POWERBROADCAST wparam={hex(wparam)}")
                        return 1
                elif msg == 0x0010:  # WM_CLOSE
                    user32.DestroyWindow(hwnd)
                    return 0
                elif msg == 0x0002:  # WM_DESTROY
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            # Register Window Class
            class_name = f"Vless2SocksPowerWatcher_{int(time.time())}"
            wc = WNDCLASS()
            wnd_proc_ref = WNDPROC(wnd_proc)  # Prevent GC
            wc.lpfnWndProc = wnd_proc_ref
            wc.hInstance = kernel32.GetModuleHandleW(None)
            wc.lpszClassName = class_name

            atom = user32.RegisterClassW(ctypes.byref(wc))
            if not atom:
                log.warning("Failed to register PowerWatcher window class")
                return

            # Top-level popup window (hidden) to receive broadcast messages
            hwnd = user32.CreateWindowExW(
                0,
                class_name,
                "Vless2SocksPowerWatcher",
                0x80000000,  # WS_POPUP
                0, 0, 0, 0,
                0,
                0,
                wc.hInstance,
                None,
            )
            self._hwnd = hwnd

            log.info(f"⚡ PowerWatcher active (HWND {hex(hwnd) if hwnd else 'None'})")

            # Win32 Message Loop
            msg = wintypes.MSG()
            while self._running:
                r = user32.GetMessageW(ctypes.byref(msg), 0, 0, 0)
                if r <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

        except Exception as e:
            log.warning(f"PowerWatcher thread error: {e}")
        finally:
            log.info("PowerWatcher thread terminated")
