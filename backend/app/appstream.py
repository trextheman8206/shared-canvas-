"""The real Blender, Godot and Obsidian, shown inside Shared Canvas.

The app runs with its window off screen and off the taskbar. Its picture is read straight from the window, so nothing
needs to be visible, and clicks, drags and typing are sent straight to it, so your own mouse and keyboard stay yours.
When Shared Canvas closes, an app that's still open comes back to the screen, so nothing unsaved is lost.
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import os
import queue
import subprocess
import threading
import sys
import time
from ctypes import wintypes as wt
from dataclasses import dataclass, field
from pathlib import Path

import psutil

WINDOWS = sys.platform == "win32"
FRAME_WIDTH, FRAME_HEIGHT = 1500, 880
OFF_SCREEN_X = -8000
BLENDER_PORT = 9876
BLENDER_NOTICE_SECONDS = 0.1
BLENDER_HOLD_SECONDS = 0.06
CHROMIUM_PORT = 9347
TARGET_RECHECK_SECONDS = 4
JPEG_QUALITY = 72
CACHE_SECONDS = 0.03
HANDS_PORT_OFFSET = 1000  # beside its connector's port: Blender listens here for your hands, and nothing but events
WM_CLOSE, WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_KEYDOWN, WM_KEYUP, WM_CHAR, WM_SETFOCUS = 0x10, 0x200, 0x20A, 0x100, 0x101, 0x102, 0x7
WM_ACTIVATE, WM_ACTIVATEAPP, WM_NCACTIVATE = 0x6, 0x1C, 0x86
SETTLE_SECONDS = 1.5
BUTTONS = {"left": (0x201, 0x202, 1), "right": (0x204, 0x205, 2), "middle": (0x207, 0x208, 0x10)}
BUTTON_KEYS = {"left": 1, "right": 2, "middle": 4}
HOLD_IDLE_SECONDS = 30
HOLD_RELEASE_SECONDS = 0.04
GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = -20, 0x80, 0x40000, 0x8000000
SWP_NOZORDER, SWP_NOACTIVATE, SWP_NOSIZE, SW_HIDE, SW_SHOWNOACTIVATE = 0x4, 0x10, 0x1, 0, 4
SM_XVIRTUALSCREEN = 76
LARGE_AREA = 1_000_000  # a main window, sized to fit; a smaller one, like a dialog or a game, keeps its size
MIN_SHOWN_AREA = 60_000
# Keys that aren't typed characters, by the name a browser gives them.
VIRTUAL_KEYS = {"Backspace": 8, "Tab": 9, "Enter": 13, "Shift": 16, "Control": 17, "Alt": 18, "Pause": 19, "CapsLock": 20, "Escape": 27, " ": 32, "PageUp": 33, "PageDown": 34, "End": 35, "Home": 36,
                "ArrowLeft": 37, "ArrowUp": 38, "ArrowRight": 39, "ArrowDown": 40, "Insert": 45, "Delete": 46, **{f"F{i}": 111 + i for i in range(1, 13)}}

if WINDOWS:
    # Copies of their own: the argument types set below would otherwise change these functions for every library in the
    # app, and the screen reader that numbers what's clickable for computer use passes them differently and broke.
    user, gdi = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32", use_last_error=True)
    user.GetWindowLongPtrW.restype = user.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
    user.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)]
    user.SendMessageTimeoutW.restype = wt.LPARAM
    user.ChildWindowFromPointEx.argtypes = [wt.HWND, wt.POINT, wt.UINT]
    user.ChildWindowFromPointEx.restype = wt.HWND
    user.MapWindowPoints.argtypes = [wt.HWND, wt.HWND, ctypes.POINTER(wt.POINT), wt.UINT]
    user.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    user.GetAncestor.restype = wt.HWND


def standalone_editor_flags() -> int:
    if WINDOWS and os.environ.get("CW_MANAGED_SERVER_JOB") == "1":
        return subprocess.CREATE_BREAKAWAY_FROM_JOB
    return 0


def _true_pixels() -> None:
    """With Windows' display scaling on, a program that hasn't asked gets scaled numbers: the picture comes out cropped
    and clicks land in the wrong place. Each thread that talks to these windows has to ask."""
    if WINDOWS:
        user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))


class _Bitmap(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("w", wt.LONG), ("h", wt.LONG), ("planes", wt.WORD), ("bits", wt.WORD), ("comp", wt.DWORD),
                ("image", wt.DWORD), ("x", wt.LONG), ("y", wt.LONG), ("used", wt.DWORD), ("important", wt.DWORD)]


def windows_of(pids: set[int], *, include_unshown: bool = False) -> list[int]:
    found: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def each(hwnd, _):
        pid = wt.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and (include_unshown or user.IsWindowVisible(hwnd)) and user.GetAncestor(hwnd, 3) == hwnd:
            box = wt.RECT()
            user.GetWindowRect(hwnd, ctypes.byref(box))
            area = (box.right - box.left) * (box.bottom - box.top)
            if area > 60_000:
                found.append((area, hwnd))
        return True
    user.EnumWindows(each, 0)
    return [hwnd for _, hwnd in sorted(found, reverse=True)]


def window_pid(hwnd: int) -> int:
    pid = wt.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def family_of(names: set[str], pid: int | None = None) -> set[int]:
    pids: set[int] = set()
    if pid:
        try:
            parent = psutil.Process(pid)
            pids = {pid, *(c.pid for c in parent.children(recursive=True))}
        except psutil.Error:
            pass
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").lower() in names:
            pids.add(process.pid)
    return pids


def _parking_x() -> int:
    """Place the preview to the left of every monitor, not just the primary display."""
    return min(OFF_SCREEN_X, user.GetSystemMetrics(SM_XVIRTUALSCREEN) - FRAME_WIDTH - 256) if WINDOWS else OFF_SCREEN_X


def _point_param(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


@dataclass
class HiddenApp:
    name: str
    command: list[str]
    process_names: set[str]
    process: subprocess.Popen | None = None
    hwnd: int | None = None
    style: int = 0
    last_hash: str = ""
    last_used: float = field(default_factory=time.monotonic)
    held: dict = field(default_factory=dict)
    hidden: dict = field(default_factory=dict)
    cached: dict = field(default_factory=dict)  # the latest picture at each size, so two screens don't grab it twice
    mods: dict = field(default_factory=dict)
    pid: int | None = None
    env: dict = field(default_factory=dict)
    extra_pids: set = field(default_factory=set)  # others whose windows count as its own, like a game its connector runs
    keep_open_after_canvas: bool = field(default=False, kw_only=True)
    _holder: threading.Thread | None = None
    _holder_jobs: queue.Queue | None = None
    _holder_thread: int = 0

    # -- starting and hiding -------------------------------------------------------------------
    def running(self) -> bool:
        return bool(self.hwnd) and bool(user.IsWindow(self.hwnd))

    def family(self) -> set[int]:
        """This copy's processes, and only its own: several people can each have one open."""
        pids: set[int] = set()
        for pid in (self.pid, *self.extra_pids):
            if pid:
                pids |= family_of(set(), pid)
        return pids

    def all_windows(self) -> list[int]:
        return windows_of(self.family())

    def _candidate_windows(self) -> list[int]:
        return self.all_windows()

    def _launch_options(self) -> tuple[list[str], dict]:
        return self.command, {}

    @staticmethod
    def _is_off_screen(hwnd: int) -> bool:
        box = wt.RECT()
        user.GetWindowRect(hwnd, ctypes.byref(box))
        return box.right <= min(0, user.GetSystemMetrics(SM_XVIRTUALSCREEN)) - 24

    def recover(self) -> bool:
        """After a restart of Shared Canvas: a hidden window it left behind is still its own."""
        _true_pixels()
        if self.running():
            return True
        ours = [hwnd for hwnd in self.all_windows() if self._is_off_screen(hwnd)]
        if ours:
            self.hwnd = ours[0]
            for hwnd in ours:
                self.hidden.setdefault(hwnd, user.GetWindowLongPtrW(hwnd, GWL_EXSTYLE) & ~(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE))
            self.style = self.hidden[self.hwnd]
            return True
        return False

    def start(self) -> None:
        if self.recover():
            return
        flags = standalone_editor_flags() if self.keep_open_after_canvas else 0
        command, options = self._launch_options()
        self.process = subprocess.Popen(command, cwd=str(Path(command[0]).parent), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        env={**os.environ, **self.env} if self.env else None, creationflags=flags, **options)
        self.pid = self.process.pid

    def find_window(self, seconds: float = 60) -> bool:
        """Wait for its window, moving it off screen the moment it appears, so it doesn't flash up. Some apps show a
        small starting window first, so every new one gets hidden, and the biggest is the one to show."""
        _true_pixels()
        end = time.monotonic() + seconds
        settled = None
        while time.monotonic() < end:
            self.keep_hidden()
            if self.hwnd and self.running():
                settled = settled or time.monotonic()
                if time.monotonic() - settled > SETTLE_SECONDS:
                    self._activate()
                    return True
            time.sleep(0.15)
        return self.running()

    def keep_hidden(self) -> None:
        """An app opens more windows as it goes: Godot's editor after its project list, a game it runs, a settings page
        in Blender. Each one is hidden as it appears, and what's shown is the newest, back to the one before when it closes."""
        _true_pixels()
        found = self._candidate_windows()
        newest = None
        for hwnd in found:
            if hwnd not in self.hidden:
                self.hidden[hwnd] = user.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
                big = self._area(hwnd) >= LARGE_AREA or not self.running()
                self._hide_window(hwnd, self.hidden[hwnd], big)
                if self._area(hwnd) >= MIN_SHOWN_AREA:
                    newest = hwnd
            elif not self._is_off_screen(hwnd):
                self._hide_window(hwnd, self.hidden[hwnd], self._area(hwnd) >= LARGE_AREA)
        if newest:
            self.hwnd, self.style = newest, self.hidden[newest]
            self._activate()
        elif not self.running() and found:
            alive = [hwnd for hwnd in self.hidden if hwnd in found]  # oldest first, as they were found
            if alive:
                self.hwnd, self.style = alive[-1], self.hidden[alive[-1]]
                self._activate()
        for hwnd in [h for h in self.hidden if not user.IsWindow(h)]:
            del self.hidden[hwnd]

    @staticmethod
    def _area(hwnd: int) -> int:
        box = wt.RECT()
        user.GetWindowRect(hwnd, ctypes.byref(box))
        return (box.right - box.left) * (box.bottom - box.top)

    def _activate(self) -> None:
        """An app that thinks it's in the background can ignore what it's sent, so it's told otherwise."""
        user.PostMessageW(self.hwnd, WM_ACTIVATEAPP, 1, 0)
        user.PostMessageW(self.hwnd, WM_NCACTIVATE, 1, 0)
        user.PostMessageW(self.hwnd, WM_ACTIVATE, 1, 0)
        user.PostMessageW(self.hwnd, WM_SETFOCUS, 0, 0)

    def application_focus(self, focused: bool) -> bool:
        """Notify a managed editor without bringing it onto the desktop."""
        if self.hwnd not in self.hidden or not self.running():
            return True
        if focused:
            return bool(user.PostMessageW(self.hwnd, WM_ACTIVATEAPP, 1, 0))
        # Godot can save on focus loss. Wait for that notification before editing its files.
        result = ctypes.c_size_t()
        return bool(user.SendMessageTimeoutW(self.hwnd, WM_ACTIVATEAPP, 0, 0, 0x3, 500, ctypes.byref(result)))

    def adopt(self, hwnd: int) -> None:
        self.hwnd = hwnd
        self.style = user.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        self.hidden[hwnd] = self.style
        self._hide_window(hwnd, self.style)
        self._activate()

    @staticmethod
    def _hide_window(hwnd: int, style: int, resize: bool = True) -> None:
        # SW_RESTORE would activate this window immediately, before it is moved.
        user.ShowWindow(hwnd, SW_HIDE)
        user.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, (style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW)
        flags = SWP_NOZORDER | SWP_NOACTIVATE | (0 if resize else SWP_NOSIZE)
        user.SetWindowPos(hwnd, 0, _parking_x(), 80, FRAME_WIDTH, FRAME_HEIGHT, flags)
        user.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        # Some editors apply their remembered placement when shown; keep the no-activate style and re-park.
        user.SetWindowPos(hwnd, 0, _parking_x(), 80, FRAME_WIDTH, FRAME_HEIGHT, flags)

    def show_on_screen(self) -> None:
        """Back to being ordinary windows, like when Shared Canvas closes with something unsaved in here."""
        _true_pixels()
        for hwnd, style in list(self.hidden.items()):
            if user.IsWindow(hwnd):
                user.ShowWindow(hwnd, SW_HIDE)
                user.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)
                user.SetWindowPos(hwnd, 0, 80, 60, min(FRAME_WIDTH, user.GetSystemMetrics(0) - 160), min(FRAME_HEIGHT, user.GetSystemMetrics(1) - 160), SWP_NOZORDER)
                user.ShowWindow(hwnd, 5)
        self.hidden.clear()
        self.hwnd = None

    def close(self) -> None:
        """Asks it to close. If there's something unsaved it asks about that in here, so it stays until it has an answer."""
        if self.running():
            user.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    def end(self) -> None:
        """Closes it whatever it's doing, for a copy that nobody's coming back to."""
        for pid in self.family():
            try:
                psutil.Process(pid).kill()
            except psutil.Error:
                pass
        self.hwnd = None
        self.hidden.clear()

    def fit(self, width: int, height: int) -> None:
        """The shape of the screen it's being watched on."""
        _true_pixels()
        if self.running():
            user.SetWindowPos(self.hwnd, 0, _parking_x(), 80, width, height, SWP_NOZORDER | SWP_NOACTIVATE)
            self.cached.clear()

    # -- the picture ---------------------------------------------------------------------------
    def size(self) -> tuple[int, int]:
        _true_pixels()
        box = wt.RECT()
        user.GetClientRect(self.hwnd, ctypes.byref(box))
        return box.right, box.bottom

    def frame(self, longest: int = 0, quality: int = JPEG_QUALITY) -> tuple[bytes, int, int, str] | None:
        """The window as a JPEG with its stamp and full size, made at most once per CACHE_SECONDS per size. The stamp lets
        each screen ask for a new picture only when there is one."""
        from PIL import Image
        size_key = (longest, quality)
        cached = self.cached.get(size_key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS and cached[1] == self.hwnd:
            return cached[2]
        width, height = self.size()
        if width < 10 or height < 10:
            return None
        screen = user.GetDC(self.hwnd)
        dc = gdi.CreateCompatibleDC(screen)
        bitmap = gdi.CreateCompatibleBitmap(screen, width, height)
        gdi.SelectObject(dc, bitmap)
        user.PrintWindow(self.hwnd, dc, 3)  # the inside of the window, with what's drawn by the graphics card
        info = _Bitmap(ctypes.sizeof(_Bitmap), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        pixels = ctypes.create_string_buffer(width * height * 4)
        gdi.GetDIBits(dc, bitmap, 0, height, pixels, ctypes.byref(info), 0)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)
        user.ReleaseDC(self.hwnd, screen)
        stamp = hashlib.blake2b(pixels.raw[::97], digest_size=12).hexdigest()
        if cached and cached[2] and cached[2][3] == stamp:
            self.cached[size_key] = (time.monotonic(), self.hwnd, cached[2])
            return cached[2]
        picture = Image.frombuffer("RGB", (width, height), pixels, "raw", "BGRX", 0, 1)
        if longest and max(width, height) > longest:
            scale = longest / max(width, height)
            picture = picture.resize((round(width * scale), round(height * scale)), Image.Resampling.BILINEAR)
        out = io.BytesIO()
        picture.save(out, "JPEG", quality=quality, optimize=False)
        result = (out.getvalue(), width, height, stamp)
        self.cached[size_key] = (time.monotonic(), self.hwnd, result)
        return result

    # -- your hands ----------------------------------------------------------------------------
    def _target(self, x: int, y: int) -> tuple[int, int, int]:
        """Some apps, like Obsidian, draw in a window inside the window, and that's the one that has to be told."""
        target = self.hwnd
        point = wt.POINT(x, y)
        for _ in range(4):
            child = user.ChildWindowFromPointEx(target, point, 1 | 4)  # skip invisible and transparent ones
            if not child or child == target:
                break
            user.MapWindowPoints(target, child, ctypes.byref(point), 1)
            target = child
        return target, point.x, point.y

    def _hold(self, target: int, code: int, down: bool) -> None:
        """Dragging and Ctrl shortcuts: an app like Godot asks Windows whether a button or key is held, rather than reading
        it from the message. So one thread shares its input for as long as something's held, and tells it so. Your real
        mouse and keyboard aren't touched."""
        thread = user.GetWindowThreadProcessId(target, None)  # a game it runs is another window, on another thread
        if self._holder is None or not self._holder.is_alive() or self._holder_thread != thread:
            self._holder_jobs = queue.Queue()
            self._holder_thread = thread
            self._holder = threading.Thread(target=self._holding, args=(thread, self._holder_jobs), daemon=True)
            self._holder.start()
        done = threading.Event()
        self._holder_jobs.put((code, down, done))
        done.wait(1)

    def _holding(self, thread: int, jobs: queue.Queue) -> None:
        mine = ctypes.windll.kernel32.GetCurrentThreadId()
        if not user.AttachThreadInput(mine, thread, True):
            return
        codes: set[int] = set()
        try:
            while True:
                try:
                    code, down, done = jobs.get(timeout=HOLD_IDLE_SECONDS if not codes else None)
                except queue.Empty:
                    return
                (codes.add if down else codes.discard)(code)
                state = (ctypes.c_ubyte * 256)()
                user.GetKeyboardState(state)
                state[code] = 0x80 if down else 0
                user.SetKeyboardState(state)
                done.set()
        finally:
            user.AttachThreadInput(mine, thread, False)

    def mouse(self, kind: str, fx: float, fy: float, button: str = "left", amount: int = 0) -> None:
        """fx and fy are from 0 to 1 across the picture."""
        width, height = self.size()
        x, y = max(0, min(width - 1, int(fx * width))), max(0, min(height - 1, int(fy * height)))
        target, cx, cy = self._target(x, y)
        keys = sum(BUTTONS[b][2] for b, down in self.held.items() if down)
        param = _point_param(cx, cy)
        if kind == "move":
            user.PostMessageW(target, WM_MOUSEMOVE, keys, param)
        elif kind == "down":
            press, _, mask = BUTTONS[button]
            self.held[button] = True
            self._activate()
            self._hold(target, BUTTON_KEYS[button], True)
            user.PostMessageW(target, WM_MOUSEMOVE, keys, param)
            user.PostMessageW(target, press, keys | mask, param)
        elif kind == "up":
            _, release, mask = BUTTONS[button]
            self.held[button] = False
            user.PostMessageW(target, release, keys & ~mask, param)
            time.sleep(HOLD_RELEASE_SECONDS)  # it reads the message, and asks about the button, a moment after this
            self._hold(target, BUTTON_KEYS[button], False)
        elif kind == "wheel":
            box = wt.RECT()
            user.GetWindowRect(self.hwnd, ctypes.byref(box))
            user.PostMessageW(target, WM_MOUSEWHEEL, ((amount & 0xFFFF) << 16) | keys, _point_param(box.left + x, box.top + y))

    def key(self, kind: str, key: str) -> None:
        target, _, _ = self._target(*[v // 2 for v in self.size()])
        if key in ("Shift", "Control", "Alt"):
            self.mods[key] = kind == "down"
            self._hold(target, VIRTUAL_KEYS[key], kind == "down")
        code = VIRTUAL_KEYS.get(key)
        if code is None and len(key) == 1:
            scan = user.VkKeyScanW(ord(key))
            code = scan & 0xFF if scan != -1 else None
        if kind == "down":
            user.PostMessageW(target, WM_SETFOCUS, 0, 0)
            if code is not None:
                user.PostMessageW(target, WM_KEYDOWN, code, 1)
            if len(key) == 1 and not (self.mods.get("Control") or self.mods.get("Alt")):
                user.PostMessageW(target, WM_CHAR, ord(key), 1)
            elif key == "Enter":
                user.PostMessageW(target, WM_CHAR, 13, 1)
            elif key == "Backspace":
                user.PostMessageW(target, WM_CHAR, 8, 1)
        elif code is not None:
            user.PostMessageW(target, WM_KEYUP, code, 0xC0000001)


class BlenderApp(HiddenApp):
    """Blender reads the real mouse for clicks, so messages can't click its menus. It has its own way to take events,
    switched on with --enable-event-simulate, and this uses that through its MCP add-on. It also means it ignores your
    real mouse and keyboard entirely while it's hidden."""

    def _launch_options(self) -> tuple[list[str], dict]:
        if not WINDOWS:
            return super()._launch_options()
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = SW_HIDE
        # Also provide Blender's initial geometry, before a first window can appear.
        command = [self.command[0], "--window-geometry", str(_parking_x()), "80",
                   str(FRAME_WIDTH), str(FRAME_HEIGHT), *self.command[1:]]
        return command, {"startupinfo": startup}

    def _candidate_windows(self) -> list[int]:
        # A hidden startup won't be visible to the default enumerator until we position and show it.
        return windows_of(self.family(), include_unshown=not self.running())

    BUTTON_NAMES = {"left": "LEFTMOUSE", "right": "RIGHTMOUSE", "middle": "MIDDLEMOUSE"}
    KEY_NAMES = {"Enter": "RET", "Escape": "ESC", "Tab": "TAB", "Backspace": "BACK_SPACE", "Delete": "DEL", " ": "SPACE", "ArrowLeft": "LEFT_ARROW", "ArrowRight": "RIGHT_ARROW",
                 "ArrowUp": "UP_ARROW", "ArrowDown": "DOWN_ARROW", "Shift": "LEFT_SHIFT", "Control": "LEFT_CTRL", "Alt": "LEFT_ALT", "Home": "HOME", "End": "END", "PageUp": "PAGE_UP", "PageDown": "PAGE_DOWN",
                 ".": "PERIOD", ",": "COMMA", "-": "MINUS", "=": "EQUAL", "/": "SLASH", "\\": "BACK_SLASH", ";": "SEMI_COLON", "'": "QUOTE", "`": "ACCENT_GRAVE", "[": "LEFT_BRACKET", "]": "RIGHT_BRACKET",
                 **{f"F{i}": f"F{i}" for i in range(1, 13)}, **{str(i): w for i, w in enumerate(("ZERO", "ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE"))},
                 **{f"Numpad{i}": f"NUMPAD_{i}" for i in range(10)}, "NumpadDecimal": "NUMPAD_PERIOD"}  # the view keys, from the Keys bar on a phone
    at: tuple[int, int] = (0, 0)

    port: int = BLENDER_PORT

    moved_to: tuple[int, int] | None = None

    def _send(self, *events: dict) -> None:
        """Straight to the little listener it was started with (blender_start.py): nothing waits for an answer, and it
        checks about 200 times a second, where its connector only looks 4 times a second."""
        import json
        import socket
        width, height = self.size()
        message = json.dumps({"w": width, "h": height, "events": list(events)}).encode()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as link:
            link.sendto(message, ("127.0.0.1", self.port + HANDS_PORT_OFFSET))

    def _event(self, kind: str, value: str, unicode: str = "") -> dict:
        return {"type": kind, "value": value, "x": self.at[0], "y": self.at[1], "unicode": unicode,
                "shift": bool(self.mods.get("Shift")), "ctrl": bool(self.mods.get("Control")), "alt": bool(self.mods.get("Alt"))}

    def mouse(self, kind: str, fx: float, fy: float, button: str = "left", amount: int = 0) -> None:
        width, height = self.size()
        self.at = (int(fx * width), height - int(fy * height))  # Blender counts up from the bottom
        move = self._event("MOUSEMOVE", "NOTHING")
        if kind == "move":
            self._send(move)
            self.moved_to = self.at
        elif kind == "down":
            if self.moved_to != self.at:
                self._send(move)  # its buttons only take a click once it has seen the pointer over them
                self.moved_to = self.at
                time.sleep(BLENDER_NOTICE_SECONDS)
            self._send(self._event(self.BUTTON_NAMES[button], "PRESS"))
        elif kind == "up":
            self._send(move, self._event(self.BUTTON_NAMES[button], "RELEASE"))
        elif kind == "wheel":
            self._send(move, self._event("WHEELUPMOUSE" if amount > 0 else "WHEELDOWNMOUSE", "PRESS"))

    def key(self, kind: str, key: str) -> None:
        if key in ("Shift", "Control", "Alt"):
            self.mods[key] = kind == "down"
        name = self.KEY_NAMES.get(key) or (key.upper() if len(key) == 1 and key.isalpha() else None)
        if name:
            self._send(self._event(name, "PRESS" if kind == "down" else "RELEASE", key if kind == "down" and len(key) == 1 else ""))


class ChromiumApp(HiddenApp):
    """Obsidian is built on Chromium, which ignores clicks sent to its window. Started with its debugging channel on, which
    only listens on this computer, it takes them through that instead."""

    port: int = CHROMIUM_PORT
    link = None
    target_checked: float = 0.0
    viewport: tuple[float, float] = (0.0, 0.0)
    calls: int = 0

    def fit(self, width: int, height: int) -> None:
        super().fit(width, height)
        self.viewport = (0.0, 0.0)  # it reads its size again next time

    def _connect(self) -> None:
        import json
        import urllib.request
        from websockets.sync.client import connect
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json", timeout=3) as reply:
            pages = [page for page in json.load(reply) if page.get("type") == "page" and page.get("webSocketDebuggerUrl")]
        if not pages:
            raise OSError("no page to talk to")
        self._drop()
        self.link = connect(pages[0]["webSocketDebuggerUrl"], origin=None, max_size=None, open_timeout=3)
        self.target_checked = time.monotonic()
        self.viewport = (0.0, 0.0)

    def _drop(self) -> None:
        if self.link:
            try:
                self.link.close()
            except Exception:
                pass
        self.link = None

    def _call(self, method: str, params: dict) -> dict:
        import json
        if not self.link or time.monotonic() - self.target_checked > TARGET_RECHECK_SECONDS:
            self._connect()  # opening a vault swaps its page for another
        self.calls += 1
        try:
            self.link.send(json.dumps({"id": self.calls, "method": method, "params": params}))
            while True:
                answer = json.loads(self.link.recv(timeout=5))
                if answer.get("id") == self.calls:
                    return answer.get("result") or {}
        except Exception:
            self._drop()
            raise OSError("lost the connection to the app")

    def _size(self) -> tuple[float, float]:
        if not self.viewport[0]:
            found = self._call("Runtime.evaluate", {"expression": "[innerWidth, innerHeight].join()"})
            width, height = str(found["result"]["value"]).split(",")
            self.viewport = (float(width), float(height))
        return self.viewport

    def _modifiers(self) -> int:
        return (1 if self.mods.get("Alt") else 0) | (2 if self.mods.get("Control") else 0) | (8 if self.mods.get("Shift") else 0)

    def mouse(self, kind: str, fx: float, fy: float, button: str = "left", amount: int = 0) -> None:
        width, height = self._size()
        at = {"x": fx * width, "y": fy * height, "modifiers": self._modifiers()}
        if kind == "move":
            held = next((b for b, down in self.held.items() if down), "none")
            self._call("Input.dispatchMouseEvent", {"type": "mouseMoved", "button": held, "buttons": 1 if held != "none" else 0, **at})
        elif kind in ("down", "up"):
            self.held[button] = kind == "down"
            mask = {"left": 1, "right": 2, "middle": 4}[button]
            self._call("Input.dispatchMouseEvent", {"type": "mousePressed" if kind == "down" else "mouseReleased", "button": button, "buttons": mask if kind == "down" else 0, "clickCount": 1, **at})
        elif kind == "wheel":
            self._call("Input.dispatchMouseEvent", {"type": "mouseWheel", "deltaX": 0, "deltaY": -amount, **at})

    def key(self, kind: str, key: str) -> None:
        if key in ("Shift", "Control", "Alt"):
            self.mods[key] = kind == "down"
        code = VIRTUAL_KEYS.get(key)
        if code is None and len(key) == 1:
            scan = user.VkKeyScanW(ord(key))
            code = scan & 0xFF if scan != -1 else 0
        event = {"type": "keyDown" if kind == "down" else "keyUp", "key": key, "windowsVirtualKeyCode": code or 0, "modifiers": self._modifiers()}
        if kind == "down" and not (self.mods.get("Control") or self.mods.get("Alt")):
            text = key if len(key) == 1 else "\r" if key == "Enter" else ""
            if text:
                event["text"] = text
        self._call("Input.dispatchKeyEvent", event)
