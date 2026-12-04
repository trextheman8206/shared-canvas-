"""Notices when the human takes over the mouse or keyboard while the agent is using the computer.

While armed (the agent is working on the desktop), the human's first real click or key press in
another app means "let me show you": `on_takeover(event)` fires once with that event, so the caller
can pause the agent, record the demonstration and carry on afterwards. The agent's own synthetic
input, and anything done inside Shared Canvas itself (approving steps, chatting, the hologram's
stop button), never counts.
"""
from __future__ import annotations

import sys
import threading

OUR_TITLES = ("shared canvas",)       # the app's browser tab and its desktop overlay windows
OUR_PROCESSES = ("claude.exe",)       # the Claude desktop app that can host the app in a pane


def is_ours(title: str, exe: str) -> bool:
    """True for windows that belong to Shared Canvas or the app hosting it."""
    title, exe = (title or "").lower(), (exe or "").lower().rsplit("\\", 1)[-1]
    return any(t in title for t in OUR_TITLES) or exe in OUR_PROCESSES


def _window_info(hwnd) -> tuple[str, str]:
    import ctypes
    from ctypes import wintypes as wt
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    root = user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(root, buf, 256)
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
    exe = ""
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if handle:
        path, size = ctypes.create_unicode_buffer(520), wt.DWORD(520)
        if kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            exe = path.value
        kernel32.CloseHandle(handle)
    return buf.value, exe


def ours_at(x: int, y: int) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes as wt
    hwnd = ctypes.windll.user32.WindowFromPoint(wt.POINT(int(x), int(y)))
    return bool(hwnd) and is_ours(*_window_info(hwnd))


def ours_in_front() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    return bool(hwnd) and is_ours(*_window_info(hwnd))


class TakeoverWatch:
    def __init__(self, computer, on_takeover) -> None:
        self.computer, self.on_takeover = computer, on_takeover
        self.armed = False
        self._listeners: list = []
        self._lock = threading.Lock()

    def arm(self) -> None:
        """Start watching (called when the agent begins a turn with computer control on)."""
        with self._lock:
            self.armed = True
            if self._listeners or sys.platform != "win32":
                return
            try:
                from pynput import keyboard, mouse
            except ImportError:
                return
            self._listeners = [mouse.Listener(on_click=self._on_click), keyboard.Listener(on_press=self._on_press)]
            for listener in self._listeners:
                listener.start()

    def disarm(self) -> None:
        with self._lock:
            self.armed = False
            for listener in self._listeners:
                listener.stop()
            self._listeners = []

    # pynput threads: keep these quick
    def _human(self) -> bool:
        return self.armed and not self.computer.ai_is_injecting()

    def _on_click(self, x, y, button, pressed):
        if pressed and self._human() and not ours_at(x, y):
            self._fire(("click", int(x), int(y), getattr(button, "name", str(button))))

    def _on_press(self, key):
        if self._human() and not ours_in_front() and getattr(key, "name", None) != "f9":
            self._fire(("key", key))

    def _fire(self, event) -> None:
        with self._lock:
            if not self.armed:
                return
            self.armed = False  # once per turn
        try:
            self.on_takeover(event)
        except Exception as e:  # never break the input hook
            print(f"[takeover] {e}", file=sys.stderr)
