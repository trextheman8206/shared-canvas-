"""Shared Canvas as a real desktop application: its own window, icon and taskbar button, with no browser.

Opening it starts the two servers in the background. Closing the window leaves them running, so your voice keys and notes
keep working with no window and no character. Opening it again comes back to them. The voice box has a Quit button, and
a setting makes closing stop everything.
"""
from __future__ import annotations

import contextlib
import ctypes
from ctypes import wintypes
import json
import os
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = int(os.getenv("CW_PORT", "8000"))
sys.path.insert(0, str(ROOT))


def note(text: str) -> None:
    """This window has no console, so problems go in a file."""
    with contextlib.suppress(OSError):
        with (ROOT / "backend" / "data" / "window.log").open("a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%H:%M:%S')} {text}\n")


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.3)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def full_screen_key() -> tuple[list[str], int]:
    """Your full screen shortcut from Settings, or F11."""
    import importlib.util
    try:
        spec = importlib.util.spec_from_file_location("shortcuts_here", ROOT / "backend" / "app" / "shortcuts.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        settings = json.loads((ROOT / "backend" / "data" / "settings.json").read_text("utf-8"))
        return module.parse((settings.get("shortcuts") or {}).get("fullscreen", "f11"))
    except Exception:
        return [], 0x7A


def keep_running() -> bool:
    try:
        settings = json.loads((ROOT / "backend" / "data" / "settings.json").read_text("utf-8"))
    except (OSError, ValueError):
        settings = {}
    return settings.get("voice_keys", True) is not False and settings.get("keep_running", True) is not False


class ExitControl:
    """Pressing X asks in the page: stay signed in, or sign out and shut everything down. If Windows is shutting down, or
    the page can't ask, it just closes, so this can never hold the window open. The page calls close_now once you've chosen."""

    def __init__(self) -> None:
        self._window = None
        self._allowed = False

    def _closing(self):
        if self._allowed:
            return True
        threading.Thread(target=self._ask, daemon=True).start()
        return False

    def _ask(self) -> None:
        try:
            asked = self._window.evaluate_js("window.__askExit ? (window.__askExit(), true) : false")
        except Exception:
            note(traceback.format_exc())
            asked = False
        if not asked:  # the sign-in page, or a page that isn't answering
            self.close_now()

    def _let_go(self, *_args) -> None:
        self._allowed = True

    def close_now(self) -> None:
        self._allowed = True
        threading.Thread(target=self._window.destroy, daemon=True).start()


_ONE_WINDOW = None  # held only while this process is starting or showing a window
_WINDOW_MUTEX = "Local\\SharedCanvas.DesktopWindow"  # older background servers retain the old AppWindow marker


def release_window_marker() -> None:
    global _ONE_WINDOW
    handle, _ONE_WINDOW = _ONE_WINDOW, None
    if handle:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        if not kernel32.CloseHandle(handle):
            note(f"Could not release the window marker: Windows error {ctypes.get_last_error()}")


def _claim_window_marker() -> bool:
    global _ONE_WINDOW
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, _WINDOW_MUTEX)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
        _ONE_WINDOW = handle
        return True
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle(handle)
    return False


def _owns_desktop_window(pid: int) -> bool:
    """The shortcut starts this installation's app_window.py with Python."""
    import psutil

    try:
        process = psutil.Process(pid)
        if process.name().casefold() not in {"pythonw.exe", "python.exe"}:
            return False
        arguments = process.cmdline()[1:]
        script = Path(next((arg for arg in arguments if not arg.startswith("-")), ""))
        if script.name.casefold() != "app_window.py":
            return False
        if not script.is_absolute():
            script = Path(process.cwd()) / script
        return script.resolve() == ROOT / "app_window.py"
    except (psutil.Error, OSError, ValueError):
        return False  # the candidate can disappear while Windows is listing it


def _desktop_window():
    """Explorer tabs can have the exact same caption as our native window."""
    user32 = ctypes.windll.user32
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    hwnd = None
    while hwnd := user32.FindWindowExW(None, hwnd, None, "Shared Canvas"):
        if user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            if user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and _owns_desktop_window(pid.value):
                return hwnd
    return None


def _activate_desktop_window(hwnd: int) -> None:
    user32 = ctypes.windll.user32
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    if user32.IsIconic(hwnd):
        user32.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
    if user32.SetForegroundWindow(hwnd):
        note("Activated the existing Shared Canvas window")
    else:
        user32.FlashWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.FlashWindow(hwnd, True)
        note("Requested attention for the existing Shared Canvas window")


def already_open() -> bool:
    """Activate the app if it is showing, or claim the next launch if the last one closed."""
    for attempt in range(61):
        claimed = _claim_window_marker()
        hwnd = _desktop_window()
        if hwnd:
            if claimed:  # a window from an older launcher may still be open
                release_window_marker()
            _activate_desktop_window(hwnd)
            return True
        if claimed:
            return False
        if attempt < 60:
            time.sleep(0.25)
    note("Another Shared Canvas launch still holds the window marker")
    return True


def main() -> None:
    if already_open():
        return
    # The window only ever shows this app, so it doesn't need the browser features meant for the wider web.
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", " ".join((
        "--disable-features=msEdgeSidebar,msWebOOUI,msPdfOOUI,msSmartScreenProtection,AutofillServerCommunication,Translate",
        "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-extensions", "--disk-cache-size=33554432",
        "--js-flags=--max-old-space-size=384")))
    import webview
    import run_servers

    # Built-in tools export files through WebView2's native Save As dialog.
    webview.settings["ALLOW_DOWNLOADS"] = True

    # Lets Windows give this its own taskbar button and icon, rather than grouping it under Python.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SharedCanvas.App")
    stop = threading.Event()
    started_here = not listening(PORT)
    with contextlib.suppress(Exception):
        import app_shortcut
        app_shortcut.set_up()  # keeps the taskbar pin working, wherever the app has been moved to
    servers = threading.Thread(target=run_servers.main, kwargs={"stop": stop}, daemon=True, name="servers")
    if started_here:
        servers.start()
        for _ in range(240):
            if listening(PORT):
                break
            time.sleep(0.25)
    exits = ExitControl()
    window = webview.create_window("Shared Canvas", f"http://localhost:{PORT}", maximized=True, background_color="#030d2e", text_select=True, js_api=exits)
    exits._window = window
    window.events.closing += exits._closing

    def closed() -> None:
        release_window_marker()
        if not keep_running():
            stop.set()

    def use_our_icon() -> None:
        """Windows would otherwise show Python's icon on the title bar and taskbar."""
        from System.Drawing import Icon
        from System import Action
        form = window.native
        form.Invoke(Action(lambda: setattr(form, "Icon", Icon(str(ROOT / "app_icon.ico")))))

    def watch_f11() -> None:
        """Windows hands this key to the page, not the window, so it has to be asked for. This catches it even while a
        tool has the keyboard. A window that's already maximized won't change its size, so it has to be un-maximized
        first, or going full screen leaves the title's space and the taskbar showing."""
        from System import Action
        from System.Windows.Forms import FormBorderStyle, FormWindowState, Keys, Screen
        form = window.native
        before = {}

        def toggle() -> None:
            if before:
                form.TopMost = False
                form.FormBorderStyle = before["style"]
                form.WindowState = FormWindowState.Normal
                form.Bounds = before["bounds"]
                form.WindowState = before["state"]
                before.clear()
            else:
                before.update(style=form.FormBorderStyle, state=form.WindowState, bounds=form.RestoreBounds if form.WindowState == FormWindowState.Maximized else form.Bounds)
                screen = Screen.FromControl(form).Bounds
                form.WindowState = FormWindowState.Normal
                form.FormBorderStyle = getattr(FormBorderStyle, "None")
                form.Bounds = screen
            give_page_the_keyboard()

        browser = getattr(form.browser, "webview", None)
        last = [0.0]

        def give_page_the_keyboard(*_args) -> None:
            """Changing the window, or coming back to it, takes the keyboard from the page, and then F11 goes nowhere. It
            needs a moment first, while Windows finishes moving things."""
            def later() -> None:
                if browser is not None and not form.IsDisposed:
                    form.BeginInvoke(Action(lambda: browser.Focus()))
            threading.Timer(0.25, later).start()

        def safe_toggle() -> None:
            try:
                toggle()
                note(f"now {form.Bounds.Width}x{form.Bounds.Height}, {form.WindowState}, {form.FormBorderStyle}")
            except Exception:
                note(traceback.format_exc())

        chosen = [full_screen_key(), time.monotonic()]

        def on_key(_sender, event) -> None:
            if time.monotonic() - chosen[1] > 3:  # you might have just changed it in Settings
                chosen[:] = [full_screen_key(), time.monotonic()]
            mods, vk = chosen[0]
            if int(event.KeyCode) != vk or event.Control != ("ctrl" in mods) or event.Alt != ("alt" in mods) or event.Shift != ("shift" in mods):
                return
            note(f"full screen key from {type(_sender).__name__}, full screen now: {bool(before)}")
            event.Handled = True
            # Either the page or the window can have the keyboard, and it's asked of both, so one press only counts once.
            if time.monotonic() - last[0] > 0.3:
                last[0] = time.monotonic()
                form.BeginInvoke(Action(safe_toggle))
        form.Activated += give_page_the_keyboard
        form.KeyPreview = True
        form.KeyDown += on_key
        if browser is not None:
            browser.KeyDown += on_key

    def when_shown() -> None:
        use_our_icon()
        with contextlib.suppress(Exception):
            from Microsoft.Win32 import SystemEvents
            SystemEvents.SessionEnding += exits._let_go  # Windows shutting down or signing out: don't stand in its way
        try:
            watch_f11()
        except Exception:
            note(f"F11 isn't available:\n{traceback.format_exc()}")

    window.events.closed += closed
    window.events.shown += when_shown
    # Its own storage folder, so settings like microphone permission are remembered between launches.
    storage = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SharedCanvas" / "app-window"
    try:
        webview.start(private_mode=False, storage_path=str(storage), gui="edgechromium")
    finally:
        release_window_marker()
    if started_here:
        while servers.is_alive():  # this process looks after them, with or without a window
            time.sleep(1)
    os._exit(0)


if __name__ == "__main__":
    main()
