"""Sending a message into the Claude desktop app itself, for a chat linked to one of its Claude Code conversations.

When the app is showing that conversation, the message goes into its own message box and its own Send button is pressed,
so the app answers in its own window, on whichever account it's signed in to, and you see it there as it happens. Shared
Canvas reads the reply from the conversation's file (linked_mirror.py). When the app shows some other conversation, or
isn't open, nothing is sent here and Shared Canvas carries on the conversation itself instead.

Only Windows UI Automation: it finds the window by its title ("<conversation name> - Claude Code"), never clicks by
position, and puts back whatever was on the clipboard if it had to paste.
"""
from __future__ import annotations

import sys
import time


def _windows():
    """The Claude app's windows, asked of Windows directly (0.07 s, where going through every window takes 2 s or more)."""
    import ctypes
    from ctypes import wintypes

    import uiautomation as auto
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            kind = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, kind, 64)
            if kind.value == "Chrome_WidgetWin_1":
                name = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, name, 256)
                if name.value.startswith("Claude"):
                    found.append(hwnd)
        return True
    user32.EnumWindows(each, 0)
    return [auto.ControlFromHandle(h) for h in found]


def _conversation(title: str):
    """The Claude app's page showing this conversation, or None."""
    for window in _windows():  # found by Windows itself by its exact name: much quicker than walking the page
        doc = window.DocumentControl(searchDepth=14, Name=f"{title} - Claude Code")
        if doc.Exists(0, 0):
            return window, doc
    return None


def shown(title: str) -> bool:
    if sys.platform != "win32" or not title:
        return False
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            return _conversation(title) is not None
    except Exception:
        return False


def _foreground() -> int:
    import ctypes
    return ctypes.windll.user32.GetForegroundWindow()


def _put_back(previous: int, claude: int) -> None:
    """The Claude app brings itself to the front when its box is filled or Send is pressed: put the window you were in
    back on top at once, and the Claude window behind it, so you stay where you were."""
    import ctypes
    user32 = ctypes.windll.user32
    now = user32.GetForegroundWindow()
    if not previous or now == previous:
        return
    this_thread = ctypes.windll.kernel32.GetCurrentThreadId()
    front_thread = user32.GetWindowThreadProcessId(now, None)
    attached = front_thread != this_thread and user32.AttachThreadInput(this_thread, front_thread, True)
    try:  # Windows lets a program give the front back only while it shares the front window's input
        user32.SetForegroundWindow(previous)
        user32.BringWindowToTop(previous)
    finally:
        if attached:
            user32.AttachThreadInput(this_thread, front_thread, False)
    if claude:  # under the window you're in, without making it active
        SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
        user32.SetWindowPos(claude, previous, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)


def send(title: str, text: str) -> bool:
    """Puts `text` in the app's message box for that conversation and presses Send. True if it went."""
    if sys.platform != "win32" or not title or not text.strip():
        return False
    previous = _foreground()
    claude = 0
    try:
        found = _conversation_hwnd(title)
        claude = found or 0
        return _send(title, text, lambda: _put_back(previous, claude))
    finally:
        for _ in range(4):  # it may come forward a moment after Send, too
            try:
                _put_back(previous, claude)
            except Exception:
                pass
            time.sleep(0.15)
        _note("your window is in front again" if _foreground() == previous else "the Claude app stayed in front")


def _conversation_hwnd(title: str) -> int | None:
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            found = _conversation(title)
            return found[0].NativeWindowHandle if found else None
    except Exception:
        return None


def _send(title: str, text: str, keep_place) -> bool:
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            found = _conversation(title)
            if not found:
                return False
            window, doc = found
            # Everything here works on the app in the background, without clicks or keys. The app still pulls itself to
            # the front when its box is filled and Send is pressed, so keep_place puts your window straight back. If any
            # step doesn't take, nothing is sent (Shared Canvas answers itself instead).
            box = doc.EditControl(searchDepth=40, Name="Prompt")
            if not box.Exists(1, 0.2):
                return _note("no message box")
            value = box.GetValuePattern()
            if (value.Value or "").strip():
                return _note("its message box has a draft in it: left alone")
            want = " ".join(text.split())[:60]
            for _ in range(3):
                value.SetValue(text)
                keep_place()
                time.sleep(0.25)
                if want in " ".join((value.Value or "").split()):
                    break
            else:
                value.SetValue("")
                return _note("the text didn't go in")
            button = doc.ButtonControl(searchDepth=40, Name="Send")
            if not button.Exists(1, 0.2):
                value.SetValue("")
                return _note("no Send button")
            for press in (lambda: button.GetInvokePattern().Invoke(), lambda: button.GetLegacyIAccessiblePattern().DoDefaultAction()):
                try:
                    press()
                except Exception:
                    continue
                keep_place()
                time.sleep(0.6)
                if not (value.Value or "").strip():  # the box emptied: it was sent
                    return _note("sent", True)
            value.SetValue("")
            return _note("Send didn't take")
    except Exception as e:
        return _note(f"error: {str(e)[:120]}")


def _note(what: str, ok: bool = False) -> bool:
    """A line in data/claude_app.log about each message sent through the app (never the message itself)."""
    try:
        from pathlib import Path
        log = Path(__file__).resolve().parent.parent / "data" / "claude_app.log"
        lines = log.read_text("utf-8").splitlines()[-200:] if log.exists() else []
        log.write_text("\n".join([*lines, time.strftime("%Y-%m-%d %H:%M:%S ") + what]) + "\n", "utf-8")
    except OSError:
        pass
    return ok
