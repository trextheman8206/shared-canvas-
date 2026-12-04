"""Shortcut keys that work anywhere in Windows, plus a clipboard history.

  Ctrl+Alt+V          clean paste: what you copied, as plain text (no fonts, colours or links)
  Ctrl+Alt+Shift+V    AI paste: your local AI fixes its spelling and grammar, then it's pasted
  Ctrl+Alt+T          text from a snip: snip with Win+Shift+S, press this, and the words are on your clipboard
  Ctrl+Alt+Space      launcher: Shared Canvas comes to the front with its quick-open box

The clipboard history keeps the last 200 things you copied as text, on this laptop only. Anything a password manager copies
is skipped: they mark it private for Windows ("ExcludeClipboardContentFromMonitorProcessing"), and that's checked first.
Idle cost: one tiny check of the clipboard's change counter every half second.
"""
from __future__ import annotations

import ctypes
import json
import threading
import time
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
user32.RegisterClipboardFormatW.restype = wintypes.UINT
user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = wintypes.LPVOID
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL

CF_UNICODETEXT, GMEM_MOVEABLE, WM_HOTKEY, WM_QUIT = 13, 0x0002, 0x0312, 0x0012
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x4000
VK_CONTROL, VK_MENU, VK_SHIFT, VK_V = 0x11, 0x12, 0x10, 0x56
KEYS = {"clean_paste": (MOD_CONTROL | MOD_ALT, VK_V, "Ctrl+Alt+V"), "ai_paste": (MOD_CONTROL | MOD_ALT | MOD_SHIFT, VK_V, "Ctrl+Alt+Shift+V"),
        "snip_text": (MOD_CONTROL | MOD_ALT, 0x54, "Ctrl+Alt+T"), "launcher": (MOD_CONTROL | MOD_ALT, 0x20, "Ctrl+Alt+Space")}
HISTORY = 200
MAX_CLIP = 20_000
PRIVATE_FORMATS = ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore", "CanIncludeInClipboardHistory")


def get_text() -> str | None:
    for _ in range(10):  # another program may have the clipboard open for a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def set_text(text: str) -> bool:
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    for _ in range(10):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
        ctypes.memmove(kernel32.GlobalLock(handle), data, size)
        kernel32.GlobalUnlock(handle)
        return bool(user32.SetClipboardData(CF_UNICODETEXT, handle))
    finally:
        user32.CloseClipboard()


def is_private() -> bool:
    """A password manager (or another app) marked what's on the clipboard as not for history."""
    for name in PRIVATE_FORMATS[:2]:
        fmt = user32.RegisterClipboardFormatW(name)
        if fmt and user32.IsClipboardFormatAvailable(fmt):
            return True
    return False


def paste() -> None:
    """Ctrl+V into whatever has focus, once the shortcut's own keys have been let go (or Ctrl+Alt+V would arrive)."""
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline and any(user32.GetAsyncKeyState(k) & 0x8000 for k in (VK_CONTROL, VK_MENU, VK_SHIFT)):
        time.sleep(0.02)
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_V, 0, 0, 0)
    user32.keybd_event(VK_V, 0, 2, 0)
    user32.keybd_event(VK_CONTROL, 0, 2, 0)


def beep(ok: bool) -> None:
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_OK if ok else winsound.MB_ICONHAND)
    except Exception:
        pass


class QuickKeys:
    """actions: name -> callable run on a worker thread when the key is pressed (the app supplies AI paste, snip, launcher)."""

    def __init__(self, root: Path, actions: dict) -> None:
        self.root = root
        self.actions = actions
        self.registered: dict[str, bool] = {}
        self.history_on = True
        self._thread_id = None
        self._lock = threading.Lock()
        self._history: list[dict] | None = None
        self._stop = threading.Event()

    # -- clipboard history ----------------------------------------------------------------------
    @property
    def _file(self) -> Path:
        return self.root / "clipboard.json"

    def history(self) -> list[dict]:
        with self._lock:
            if self._history is None:
                try:
                    self._history = json.loads(self._file.read_text("utf-8"))
                except (OSError, ValueError):
                    self._history = []
            return list(self._history)

    def _remember(self, text: str) -> None:
        text = text.strip()
        if not text or len(text) > MAX_CLIP:
            return
        items = [h for h in self.history() if h["text"] != text]
        items.insert(0, {"text": text, "at": time.time()})
        with self._lock:
            self._history = items[:HISTORY]
            self.root.mkdir(parents=True, exist_ok=True)
            self._file.write_text(json.dumps(self._history, ensure_ascii=False), "utf-8")

    def clear(self) -> None:
        with self._lock:
            self._history = []
            self._file.unlink(missing_ok=True)

    def search(self, words: str, limit: int = 20) -> list[dict]:
        needle = str(words or "").lower().split()
        return [h for h in self.history() if all(w in h["text"].lower() for w in needle)][:limit]

    def _watch(self) -> None:
        last = user32.GetClipboardSequenceNumber()
        while not self._stop.wait(0.5):
            now = user32.GetClipboardSequenceNumber()
            if now == last or not self.history_on:
                last = now
                continue
            last = now
            if is_private():
                continue
            text = get_text()
            if text:
                self._remember(text)

    # -- the keys ---------------------------------------------------------------------------------
    def _keys(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        ids = {}
        for i, (name, (mods, key, _)) in enumerate(KEYS.items(), start=1):
            ok = bool(user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, key))
            self.registered[name] = ok
            if ok:
                ids[i] = name
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in ids:
                threading.Thread(target=self._run, args=(ids[msg.wParam],), daemon=True).start()
        for i in ids:
            user32.UnregisterHotKey(None, i)

    def _run(self, name: str) -> None:
        try:
            if name == "clean_paste":
                text = get_text()
                if text is None:
                    return beep(False)
                set_text(text)  # just the words: any fonts, colours and links are left behind
                paste()
            else:
                self.actions[name]()
        except Exception:
            beep(False)

    def start(self) -> None:
        threading.Thread(target=self._keys, name="quick-keys", daemon=True).start()
        threading.Thread(target=self._watch, name="clipboard-history", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    def describe(self) -> dict:
        return {"keys": [{"name": n, "keys": KEYS[n][2], "working": self.registered.get(n, False)} for n in KEYS],
                "history_on": self.history_on, "history": len(self.history())}


TOOL = {"name": "clipboard_history", "description": "Search the last 200 things the person copied (text only, kept on this laptop; password "
                                                  "managers' copies are never kept). Use it for 'that link I copied earlier' and the like.",
        "parameters": {"type": "object", "properties": {"words": {"type": "string", "description": "Words to find; empty for the most recent"}}}}
WORDS = __import__("re").compile(r"\b(copied|clipboard|copy history|i copied|pasted)\b", __import__("re").I)
