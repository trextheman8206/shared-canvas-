"""A small separate program: watches for the voice keys and draws the little voice box on the screen.

It's separate because a keyboard hook has to answer Windows at once, for every key pressed in every app, and the main
app can be busy. It reads nothing but its three shortcuts, Ctrl+V, Ctrl+C and Ctrl+N unless you've changed them. Everything else passes
straight through and isn't looked at, and a quick tap of those three still does what it normally does.

Hold a shortcut to use it. Or tap the typing one twice to talk with your hands free, and press it once more when you're done.

It talks over its stdin and stdout as lines of JSON, and it ends when the app does.
"""
from __future__ import annotations

import ctypes
import json
import queue
import sys
import threading
import time
from collections import deque
from ctypes import wintypes

HOLD_SECONDS = 0.4
DOUBLE_TAP_SECONDS = 0.4
KEYS = {0x56: "talk", 0x43: "type", 0x4E: "notes"}  # V, C, N
VK_ESC = 0x1B
VK_PROBE = 0x87  # F24: no keyboard has it, so the helper can check it's allowed to press keys
VK_CONTROL, VK_LCONTROL, VK_RCONTROL, VK_SHIFT, VK_MENU, VK_LWIN, VK_RWIN = 0x11, 0xA2, 0xA3, 0x10, 0x12, 0x5B, 0x5C
MOD_PRESS = {"ctrl": VK_CONTROL, "alt": VK_MENU, "shift": VK_SHIFT, "win": VK_LWIN}
MOD_KEYS = {"ctrl": (VK_CONTROL, VK_LCONTROL, VK_RCONTROL), "alt": (VK_MENU, 0xA4, 0xA5), "shift": (VK_SHIFT, 0xA0, 0xA1), "win": (VK_LWIN, VK_RWIN)}
WH_KEYBOARD_LL, WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP, LLKHF_INJECTED = 13, 0x100, 0x101, 0x104, 0x105, 0x10
INPUT_KEYBOARD, KEYEVENTF_KEYUP = 1, 0x2
WM_TIMER, REHOOK_MS = 0x113, 15000

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
user32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p)
user32.SetTimer.restype = ctypes.c_size_t
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("padding", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def held(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def mod_held(mod: str) -> bool:
    if mod == "ctrl":
        return held(VK_LCONTROL) or held(VK_RCONTROL)
    if mod == "win":
        return held(VK_LWIN) or held(VK_RWIN)
    return held(MOD_PRESS[mod])


def press(*steps: tuple[int, bool]) -> None:
    items = (INPUT * len(steps))()
    for item, (vk, up) in zip(items, steps):
        item.type = INPUT_KEYBOARD
        item.u.ki = KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, 0)
    user32.SendInput(len(steps), items, ctypes.sizeof(INPUT))


_outbox: queue.Queue = queue.Queue()


def _send_out() -> None:
    while True:
        line = _outbox.get()
        try:
            sys.stdout.write(line)
            sys.stdout.flush()
        except (OSError, ValueError):
            pass


def tell(**message) -> None:
    """Never waits: it's called from the key watcher, which must answer Windows at once or the keys stop working."""
    _outbox.put(json.dumps(message) + "\n")


threading.Thread(target=_send_out, daemon=True).start()


class Keys:
    """Tap: the normal copy, paste or new, sent on just after. Hold: voice. Two taps of Ctrl+C: voice until the next one.
    The tap is sent from another thread because it comes back through this same hook."""

    def __init__(self) -> None:
        self.bindings: dict[int, tuple[str, tuple[str, ...]]] = {vk: (kind, ("ctrl",)) for vk, kind in KEYS.items()}  # main key: what it does, and its Ctrl, Alt and so on
        self.paused = False  # while you're choosing new keys in Settings
        self.waiting: int | None = None  # pressed, not yet long enough to count as held
        self.active: int | None = None
        self.eat_up: int | None = None
        self.hands_free = False
        self.last_tap = 0.0
        self.noted_injected = 0.0
        self.own_until = 0.0  # the copy or paste this program sends on for a tap isn't someone else's
        self.timer: threading.Timer | None = None
        self.can_send = True  # False if Windows won't let this program press keys: then it never holds yours back
        self.probe_seen = threading.Event()
        self.proc = HOOKPROC(self.on_key)  # kept, or it'd be collected while Windows still calls it

    def probe(self) -> None:
        """A quick tap of a shortcut works by holding it back and pressing it again just after. If this program isn't
        allowed to press keys (started from somewhere sandboxed), that would swallow your Ctrl+C, V and N, so check first
        with a key nothing uses (F24), and if it never comes back, let every key straight through."""
        time.sleep(0.5)
        press((VK_PROBE, False), (VK_PROBE, True))
        if not self.probe_seen.wait(2.0):
            self.can_send = False
            tell(event="error", text="Windows isn't letting the voice keys helper press keys, so it's letting your shortcuts through untouched. Restart Shared Canvas from its desktop shortcut.")

    def set_bindings(self, items: list[dict]) -> None:
        self.bindings = {int(i["vk"]): (str(i["kind"]), tuple(i["mods"])) for i in items}
        self.waiting = self.active = self.eat_up = None
        self.hands_free = False

    @property
    def type_key(self) -> int | None:
        return next((vk for vk, (kind, _) in self.bindings.items() if kind == "type"), None)

    def _mods_match(self, vk: int) -> bool:
        wanted = self.bindings[vk][1]
        return all(mod_held(m) == (m in wanted) for m in MOD_KEYS)

    def _held_long_enough(self, vk: int) -> None:
        if self.waiting == vk:
            self.waiting, self.active = None, vk
            tell(event="start", kind=self.bindings[vk][0])

    def _tap(self, vk: int) -> None:
        self.own_until = time.monotonic() + 1.0
        threading.Thread(target=self._send_tap, args=(vk,), daemon=True).start()

    def _send_tap(self, vk: int) -> None:
        mods = self.bindings[vk][1] if vk in self.bindings else ()
        press(*((MOD_PRESS[m], False) for m in mods), (vk, False), (vk, True))
        for m in mods:
            if not mod_held(m):
                press((MOD_PRESS[m], True))

    def _finish(self, vk: int) -> None:
        self.active = None
        tell(event="end", kind=self.bindings[vk][0] if vk in self.bindings else "")

    def _released_quickly(self, vk: int) -> None:
        """A tap, unless it's the second one of Ctrl+C."""
        if vk == self.type_key:
            now = time.monotonic()
            if self.last_tap and now - self.last_tap < DOUBLE_TAP_SECONDS:
                self.last_tap, self.hands_free = 0.0, True
                tell(event="start", kind="type", hands_free=True)
                return
            self.last_tap = now
        tell(event="tap", kind=self.bindings[vk][0] if vk in self.bindings else "")  # for the log: the key was seen
        self._tap(vk)

    def on_key(self, code: int, wparam: int, lparam: int) -> int:
        if code == 0:
            info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            vk, down = int(info.vkCode), wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
            if vk == VK_PROBE and info.flags & LLKHF_INJECTED:
                self.probe_seen.set()
                return 1  # the check's own key: nobody else needs it
            if not self.can_send:
                return user32.CallNextHookEx(None, code, wparam, lparam)
            if not info.flags & LLKHF_INJECTED:  # what the AI and this program press isn't the person
                if self._handle(vk, down):
                    return 1
            elif down and vk in self.bindings and time.monotonic() > self.own_until and time.monotonic() - self.noted_injected > 10:
                # A program (a key remapper, remote control) sent the key, not the keyboard: say so, for the log
                self.noted_injected = time.monotonic()
                tell(event="injected", kind=self.bindings[vk][0])
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _handle(self, vk: int, down: bool) -> bool:
        if self.paused:
            return False
        if self.hands_free:
            if vk == VK_ESC and down:
                self.hands_free = False
                tell(event="cancel", kind="type")
                return True
            if vk == self.type_key and down and self._mods_match(vk):
                self.hands_free, self.eat_up = False, vk
                tell(event="end", kind="type")
                return True
        if vk in self.bindings:
            if down:
                if vk in (self.waiting, self.active) or vk == self.eat_up:
                    return True  # the key repeating while held
                if self.waiting is None and self.active is None and self._mods_match(vk):
                    self.waiting = vk
                    self.timer = threading.Timer(HOLD_SECONDS, self._held_long_enough, (vk,))
                    self.timer.daemon = True
                    self.timer.start()
                    return True
                return False
            if vk == self.eat_up:
                self.eat_up = None
                return True
            if vk == self.waiting:
                self.waiting = None
                self.timer.cancel()
                self._released_quickly(vk)
                return True
            if vk == self.active:
                self._finish(vk)
                return True
            return False
        pressed = self.waiting if self.waiting is not None else self.active
        if not down and pressed is not None and pressed in self.bindings and any(vk in MOD_KEYS[m] for m in self.bindings[pressed][1]):  # let go of Ctrl first
            if self.waiting is not None:
                vk_was, self.waiting, self.eat_up = self.waiting, None, self.waiting
                self.timer.cancel()
                self._released_quickly(vk_was)
            elif self.active is not None:
                self.eat_up = self.active
                self._finish(self.active)
        return False

    def _hook(self):
        return user32.SetWindowsHookExW(WH_KEYBOARD_LL, self.proc, kernel32.GetModuleHandleW(None), 0)

    def run(self) -> None:
        hook = self._hook()
        if not hook:
            tell(event="error", text=f"Couldn't watch the keys: {ctypes.get_last_error()}")
            return
        tell(event="ready")
        threading.Thread(target=self.probe, daemon=True).start()
        # Windows quietly takes a key watcher away if it's ever slow to answer (this program drawing the voice box can
        # hold it up), and then the voice keys just stop working. So it's put back fresh every little while, between
        # presses, which costs nothing.
        user32.SetTimer(None, 0, REHOOK_MS, None)
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message == WM_TIMER:
                if self.waiting is None and self.active is None and not self.hands_free and (fresh := self._hook()):
                    user32.UnhookWindowsHookEx(hook)
                    hook = fresh
                continue
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))


class Card:
    """The voice box. It never takes the keyboard from the app you're in. Drag it anywhere, and hover it for its buttons."""
    BG, INK, MUTED = "#111a36", "#e6ebf5", "#93a0b8"
    BARS = 22

    def __init__(self) -> None:
        import tkinter as tk
        self.tk = tk
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=self.BG, highlightthickness=1, highlightbackground="#2a3550")
        self.body = tk.Frame(self.root, bg=self.BG, padx=10, pady=7)
        self.body.pack(fill="both", expand=True)
        self.extra = tk.Frame(self.root, bg=self.BG, padx=10)
        self.inbox: queue.Queue = queue.Queue()
        self.keys: Keys | None = None
        self.color, self.pill, self.position = "#22d3ee", False, None
        self.buttons: list[dict] = []
        self.levels = deque([0.0] * self.BARS, maxlen=self.BARS)
        self.canvas = None
        self.state = "hidden"  # hidden | pill | showing | asking
        self.hovering = False
        self.left_at = 0.0
        self.drag: tuple[int, int, int, int] | None = None
        self.root.update_idletasks()
        self._no_focus()
        self.root.bind_all("<ButtonPress-1>", self._press)
        self.root.bind_all("<B1-Motion>", self._move)
        self.root.bind_all("<ButtonRelease-1>", self._release)
        self.root.after(60, self._read)
        self.root.after(120, self._watch_pointer)

    def _no_focus(self) -> None:
        GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW = -20, 0x08000000, 0x80
        handle = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        user32.SetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
        user32.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW(handle, GWL_EXSTYLE, user32.GetWindowLongPtrW(handle, GWL_EXSTYLE) | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)

    def _can_type(self, on: bool) -> None:
        """A reply box needs the keyboard: only while you're typing in it does this window take it, then it gives it back."""
        GWL_EXSTYLE, WS_EX_NOACTIVATE = -20, 0x08000000
        handle = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        style = user32.GetWindowLongPtrW(handle, GWL_EXSTYLE)
        user32.SetWindowLongPtrW(handle, GWL_EXSTYLE, (style & ~WS_EX_NOACTIVATE) if on else (style | WS_EX_NOACTIVATE))
        if on:
            user32.SetForegroundWindow(handle)

    def _notify(self, order: dict) -> None:
        """A note from Shared Canvas while you're away from it: the AI finished, or asks you something. Answer from here:
        its choices as buttons, or type a reply. Open brings the app up."""
        tk = self.tk
        self.state = "asking"
        self.hovering = False
        self.extra.pack_forget()
        self._clear()
        nid = order.get("id")
        tk.Label(self.body, text=str(order.get("title", "Shared Canvas"))[:80], fg=self.color, bg=self.BG, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        tk.Label(self.body, text=str(order.get("text", ""))[:420], fg=self.INK, bg=self.BG, font=("Segoe UI", 10), wraplength=340, justify="left").pack(anchor="w", pady=(2, 6))
        for choice in order.get("choices") or []:
            tk.Button(self.body, text=str(choice)[:70], anchor="w", relief="flat", bg="#1c2540", fg=self.INK, activebackground=self.color, takefocus=0,
                      font=("Segoe UI", 10), padx=10, pady=3, command=lambda c=choice: self._answered(nid, c)).pack(fill="x", pady=2)
        row = tk.Frame(self.body, bg=self.BG)
        row.pack(fill="x", pady=(4, 0))
        entry = tk.Entry(row, bg="#0b1226", fg=self.INK, insertbackground=self.INK, relief="flat", font=("Segoe UI", 10), width=30)
        entry.pack(side="left", fill="x", expand=True, ipady=4)
        entry.insert(0, "")
        entry.bind("<Button-1>", lambda e: (self._can_type(True), entry.focus_force()))
        entry.bind("<Return>", lambda e: entry.get().strip() and self._answered(nid, entry.get().strip()))
        entry.bind("<Escape>", lambda e: self._dismiss())
        self._button(row, "Send", lambda: entry.get().strip() and self._answered(nid, entry.get().strip())).pack(side="left", padx=(6, 0))
        foot = tk.Frame(self.body, bg=self.BG)
        foot.pack(fill="x", pady=(6, 0))
        self._button(foot, "Open Shared Canvas", lambda: (tell(event="notify_open", id=nid), self._dismiss())).pack(side="left")
        self._button(foot, "Dismiss", self._dismiss).pack(side="left", padx=(6, 0))
        self._place()

    def _answered(self, nid, text: str) -> None:
        tell(event="notify_reply", id=nid, text=str(text)[:4000])
        self._dismiss()

    def _dismiss(self) -> None:
        self._can_type(False)
        self.state = "hidden"
        self._clear()
        self.root.withdraw()
        if self.pill:
            self._show_pill()

    # -- moving it -------------------------------------------------------------------------------
    def _press(self, event) -> None:
        self.drag = (event.x_root, event.y_root, self.root.winfo_x(), self.root.winfo_y())

    def _move(self, event) -> None:
        if self.drag:
            sx, sy, wx, wy = self.drag
            if abs(event.x_root - sx) + abs(event.y_root - sy) > 3:
                self.position = [wx + event.x_root - sx, wy + event.y_root - sy]
                self.root.geometry(f"+{self.position[0]}+{self.position[1]}")

    def _release(self, event) -> None:
        if self.drag and self.position and [self.root.winfo_x(), self.root.winfo_y()] == self.position and (self.drag[2], self.drag[3]) != tuple(self.position):
            tell(event="moved", x=self.position[0], y=self.position[1])
        self.drag = None

    # -- hovering: its buttons slide out -----------------------------------------------------------
    def _watch_pointer(self) -> None:
        try:
            if self.state in ("pill", "showing") and self.root.winfo_viewable():
                x, y = self.root.winfo_pointerxy()
                inside = self.root.winfo_rootx() - 4 <= x <= self.root.winfo_rootx() + self.root.winfo_width() + 4 and self.root.winfo_rooty() - 4 <= y <= self.root.winfo_rooty() + self.root.winfo_height() + 4
                if inside:
                    self.left_at = time.monotonic()
                    if not self.hovering and self.buttons:
                        self.hovering = True
                        self._draw_buttons()
                        self._place()
                elif self.hovering and time.monotonic() - self.left_at > 0.5 and not self.drag:
                    self.hovering = False
                    self.extra.pack_forget()
                    self._place()
        finally:
            self.root.after(120, self._watch_pointer)

    def _draw_buttons(self) -> None:
        for child in self.extra.winfo_children():
            child.destroy()
        for item in self.buttons:
            self._button(self.extra, item["label"], lambda i=item["id"]: tell(event="button", id=i)).pack(side="left", padx=(0, 6), pady=(0, 7))
        self.extra.pack(fill="x")

    def _button(self, parent, label, command):
        return self.tk.Button(parent, text=str(label)[:40], relief="flat", bg="#1c2540", fg=self.INK, activebackground=self.color, takefocus=0, font=("Segoe UI", 9), padx=8, pady=2, command=command)

    # -- what it shows -----------------------------------------------------------------------------
    def _read(self) -> None:
        try:
            while True:
                self._do(self.inbox.get_nowait())
        except queue.Empty:
            pass
        self.root.after(50, self._read)

    def _clear(self) -> None:
        for child in self.body.winfo_children():
            child.destroy()
        self.canvas = None

    def _place(self) -> None:
        self.root.update_idletasks()
        width, height = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        screen_w, screen_h = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x, y = self.position or (screen_w - width - 18, screen_h - height - 62)
        self.root.geometry(f"+{max(0, min(x, screen_w - width))}+{max(0, min(y, screen_h - height))}")
        self.root.deiconify()
        self.root.attributes("-topmost", True)

    def _bars(self, width: int, height: int) -> None:
        self.canvas = self.tk.Canvas(self.body, width=width, height=height, bg=self.BG, highlightthickness=0)
        self.canvas.pack(anchor="w")
        self.levels = deque([0.0] * self.BARS, maxlen=self.BARS)
        self._draw_bars()

    def _draw_bars(self) -> None:
        if not self.canvas:
            return
        self.canvas.delete("all")
        width, height = int(self.canvas["width"]), int(self.canvas["height"])
        step = width / self.BARS
        for i, level in enumerate(self.levels):
            bar = max(3.0, level * height)
            x = i * step + step / 2
            self.canvas.create_line(x, (height - bar) / 2, x, (height + bar) / 2, fill=self.color, width=max(2.0, step * 0.55), capstyle="round")

    def _show_pill(self) -> None:
        self._clear()
        if not self.pill:
            self.extra.pack_forget()
            self.state, self.hovering = "hidden", False
            self.root.withdraw()
            return
        self.state = "pill"
        self._bars(66, 12)
        self._place()

    def _do(self, order: dict) -> None:
        kind = order.get("do")
        if kind == "level":
            if self.canvas:
                self.levels.append(max(0.0, min(1.0, float(order.get("v", 0)))))
                self._draw_bars()
        elif kind == "style":
            self.color, self.pill = str(order.get("color") or self.color), bool(order.get("pill"))
            self.position = order.get("position") or self.position
            if self.state in ("hidden", "pill"):
                self._show_pill()
        elif kind == "buttons":
            self.buttons = list(order.get("items") or [])
            if self.hovering:
                self._draw_buttons()
        elif kind == "hide":
            self._show_pill()
        elif kind == "show":
            self.state = "showing"
            self._clear()
            color = order.get("dot") or self.color
            line = self.tk.Frame(self.body, bg=self.BG)
            line.pack(anchor="w")
            self.tk.Label(line, text="●", fg=color, bg=self.BG, font=("Segoe UI", 11)).pack(side="left", padx=(0, 6))
            self.tk.Label(line, text=str(order.get("text", ""))[:90], fg=self.INK, bg=self.BG, font=("Segoe UI", 10)).pack(side="left")
            if order.get("small"):
                self.tk.Label(self.body, text=str(order["small"])[:110], fg=self.MUTED, bg=self.BG, font=("Segoe UI", 8), wraplength=320, justify="left").pack(anchor="w")
            if order.get("bars"):
                self._bars(170, 26)
            if order.get("copy"):
                self._button(self.body, "📋 Copy it", lambda: tell(event="button", id="copy")).pack(anchor="w", pady=(4, 0))
            self._place()
        elif kind == "ask":
            self.state = "asking"
            self.hovering = False
            self.extra.pack_forget()
            self._clear()
            self.tk.Label(self.body, text=str(order.get("text", ""))[:90], fg=self.INK, bg=self.BG, font=("Segoe UI", 10, "bold")).pack(anchor="w")
            if order.get("small"):
                self.tk.Label(self.body, text=str(order["small"])[:110], fg=self.MUTED, bg=self.BG, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 6))
            for choice in order.get("choices", []):
                self.tk.Button(self.body, text=str(choice["label"])[:60], anchor="w", relief="flat", bg="#1c2540", fg=self.INK, activebackground=self.color, takefocus=0, font=("Segoe UI", 10),
                               padx=10, pady=3, command=lambda c=choice["id"]: tell(event="chose", id=order.get("id"), choice=c)).pack(fill="x", pady=2)
            self._place()
        elif kind == "notify":
            self._notify(order)
        elif kind == "keys":
            if self.keys:
                self.keys.set_bindings(order.get("items") or [])
        elif kind == "pause_keys":
            if self.keys:
                self.keys.paused = bool(order.get("on"))
        elif kind == "quit":
            self.root.destroy()
            sys.exit(0)


def main() -> None:
    card = Card()

    def listen() -> None:
        for line in sys.stdin:
            try:
                card.inbox.put(json.loads(line))
            except ValueError:
                pass
        kernel32.ExitProcess(0)  # the app has gone, so this does too

    threading.Thread(target=listen, daemon=True).start()
    card.keys = Keys()
    threading.Thread(target=card.keys.run, daemon=True).start()
    card.root.mainloop()


if __name__ == "__main__":
    main()
