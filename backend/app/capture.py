"""The Ctrl+S arrow tool: point at something on screen, frame it yourself, and tell the AI what to do.

Pressing Ctrl+S freezes the screen in a full-screen window (only in memory, nothing is saved):
1. drag an arrow at what you mean (drag either end to adjust it, as often as you like);
2. drag a box around the part to send;
3. type or say what you want, then send.
The finished picture exists only in memory, and the agent drops it when the turn ends.
"""
from __future__ import annotations

import base64
import ctypes
import io
import math
import queue
import sys
import threading
import time

MOD_CONTROL, MOD_NOREPEAT = 0x0002, 0x4000
WM_HOTKEY, VK_S, VK_CONTROL, KEYUP = 0x0312, 0x53, 0x11, 0x0002
WM_NEW_KEYS = 0x8001
MOD_FLAGS = {"alt": 0x0001, "ctrl": MOD_CONTROL, "shift": 0x0004, "win": 0x0008}
MOD_VK = {"alt": 0x12, "ctrl": VK_CONTROL, "shift": 0x10, "win": 0x5B}
ARROW_COLOR = (255, 45, 85)
HANDLE_RADIUS = 14
MAX_SEND_WIDTH = 1568
FULL_SCREEN_WIDTH = 1280  # the size of the agent's own screenshots


def compose(image, arrow: tuple, box: tuple) -> dict:
    """The picture to send: the arrow drawn on the screen image, cropped to the box. Pure, for tests.
    arrow = (tail_x, tail_y, tip_x, tip_y) and box = (left, top, right, bottom), in image pixels."""
    from PIL import ImageDraw
    tail_x, tail_y, tip_x, tip_y = arrow
    canvas = image.convert("RGB")
    draw = ImageDraw.Draw(canvas)
    width = max(4, round(image.width / 320))
    angle = math.atan2(tip_y - tail_y, tip_x - tail_x)
    head = width * 5
    neck = (tip_x - head * math.cos(angle) * 0.8, tip_y - head * math.sin(angle) * 0.8)
    draw.line([(tail_x, tail_y), neck], fill=ARROW_COLOR, width=width)
    draw.polygon([(tip_x, tip_y),
                  (tip_x - head * math.cos(angle - 0.45), tip_y - head * math.sin(angle - 0.45)),
                  (tip_x - head * math.cos(angle + 0.45), tip_y - head * math.sin(angle + 0.45))], fill=ARROW_COLOR)
    left, top, right, bottom = box
    cropped = canvas.crop((left, top, right, bottom))
    if cropped.width > MAX_SEND_WIDTH:
        cropped = cropped.resize((MAX_SEND_WIDTH, round(cropped.height * MAX_SEND_WIDTH / cropped.width)))
    out = io.BytesIO()
    cropped.save(out, "PNG")
    scale = min(1.0, FULL_SCREEN_WIDTH / image.width)  # the agent's screenshots are this much smaller
    return {"media_type": "image/png", "data": base64.b64encode(out.getvalue()).decode(),
            "width": cropped.width, "height": cropped.height,
            "tip": [round(tip_x * scale), round(tip_y * scale)]}


class HotkeyThread:
    """Ctrl+S everywhere, through Windows' own hotkey list, so apps don't also save.

    The AI's own Ctrl+S (it saves in Blender that way), recording and Train mode all pass through as a
    normal save: `should_pass()` decides."""

    def __init__(self, on_press, should_pass) -> None:
        self.on_press, self.should_pass = on_press, should_pass
        self.error: str | None = None
        self.mods, self.vk = ["ctrl"], VK_S
        self._thread_id = 0

    def set_keys(self, mods: list[str], vk: int) -> None:
        """A new shortcut, from Settings. Windows wants the thread that holds a hotkey to be the one that changes it."""
        self.mods, self.vk = list(mods), vk
        if self._thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_NEW_KEYS, 0, 0)

    def start(self) -> None:
        if sys.platform == "win32":
            threading.Thread(target=self._main, name="capture-hotkey", daemon=True).start()

    def _main(self) -> None:
        from ctypes import wintypes
        user32 = ctypes.windll.user32

        def register() -> bool:
            flags = MOD_NOREPEAT | sum(MOD_FLAGS[m] for m in self.mods)
            done = bool(user32.RegisterHotKey(None, 1, flags, self.vk))
            self.error = None if done else "another app already uses that shortcut"
            if not done:
                print(f"[capture] {self.error}", file=sys.stderr)
            return done

        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        register()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_NEW_KEYS:
                user32.UnregisterHotKey(None, 1)
                register()
                continue
            if msg.message != WM_HOTKEY:
                continue
            if self.should_pass():
                user32.UnregisterHotKey(None, 1)
                pressed = [MOD_VK[m] for m in self.mods]
                for key in pressed:
                    user32.keybd_event(key, 0, 0, 0)
                user32.keybd_event(self.vk, 0, 0, 0)
                user32.keybd_event(self.vk, 0, KEYUP, 0)
                for key in reversed(pressed):
                    user32.keybd_event(key, 0, KEYUP, 0)
                time.sleep(0.05)
                register()
            else:
                try:
                    self.on_press()
                except Exception as e:
                    print(f"[capture] {e}", file=sys.stderr)


class CaptureUI:
    """The full-screen tool. Tk lives on one long-lived thread of its own, like the hologram's box."""

    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self.busy = False

    def open(self, image, on_done, voice=None) -> None:
        """on_done(result) gets compose()'s dict plus "prompt". voice(stop_event) -> text, or None."""
        if self.busy:
            return
        self.busy = True
        if self._thread is None:
            self._thread = threading.Thread(target=self._main, name="capture-ui", daemon=True)
            self._thread.start()
        self._q.put((image, on_done, voice))

    def _main(self) -> None:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()

        def poll():
            try:
                image, on_done, voice = self._q.get_nowait()
            except queue.Empty:
                root.after(50, poll)
                return
            try:
                self._session(tk, root, image, on_done, voice)
            except Exception as e:
                print(f"[capture] {e}", file=sys.stderr)
                self.busy = False
                root.after(50, poll)
                return
            root.after(50, poll)

        poll()
        root.mainloop()

    def _session(self, tk, root, image, on_done, voice) -> None:
        from PIL import ImageTk
        win = tk.Toplevel(root)
        win.title("Shared Canvas arrow tool")  # the title keeps this out of take-over detection
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.geometry(f"{image.width}x{image.height}+0+0")
        canvas = tk.Canvas(win, width=image.width, height=image.height, highlightthickness=0, cursor="crosshair")
        canvas.pack()
        photo = ImageTk.PhotoImage(image)
        canvas.create_image(0, 0, anchor="nw", image=photo)
        canvas.photo = photo

        state = {"step": "arrow", "arrow": None, "box": None, "drag": None, "stop_voice": threading.Event()}
        bar = tk.Frame(win, bg="#0e1a26", padx=12, pady=8, highlightthickness=1, highlightbackground="#3ce6ff")
        hint = tk.Label(bar, bg="#0e1a26", fg="#e8fbff", font=("Segoe UI", 11))
        hint.pack(side="left", padx=(0, 12))
        next_btn = tk.Button(bar, text="Next", relief="flat", bg="#3ce6ff", fg="#06202c", font=("Segoe UI", 10, "bold"), padx=12)
        next_btn.pack(side="left")
        back_btn = tk.Button(bar, text="Back", relief="flat", bg="#25506a", fg="#e8fbff", font=("Segoe UI", 10), padx=10)
        back_btn.pack(side="left", padx=6)
        cancel_btn = tk.Button(bar, text="Cancel (Esc)", relief="flat", bg="#25506a", fg="#e8fbff", font=("Segoe UI", 10), padx=10)
        cancel_btn.pack(side="left")
        canvas.create_window(image.width // 2, 28, window=bar, anchor="n", tags="bar")

        prompt_bar = tk.Frame(win, bg="#0e1a26", padx=12, pady=10, highlightthickness=1, highlightbackground="#3ce6ff")
        tk.Label(prompt_bar, text="What should the AI do with this?", bg="#0e1a26", fg="#8fdcef",
                 font=("Segoe UI", 10)).pack(anchor="w")
        row = tk.Frame(prompt_bar, bg="#0e1a26")
        row.pack(fill="x", pady=(6, 0))
        entry = tk.Entry(row, width=52, bg="#13283a", fg="#e8fbff", insertbackground="#3ce6ff", relief="flat",
                         font=("Segoe UI", 12))
        entry.pack(side="left", ipady=5)
        mic_btn = tk.Button(row, text="🎤", relief="flat", bg="#25506a", fg="#e8fbff", padx=8)
        send_btn = tk.Button(row, text="Send", relief="flat", bg="#3ce6ff", fg="#06202c", font=("Segoe UI", 10, "bold"), padx=14)
        if voice:
            mic_btn.pack(side="left", padx=6)
        send_btn.pack(side="left", padx=(6, 0))

        def close():
            state["stop_voice"].set()
            self.busy = False
            win.destroy()

        def draw():
            canvas.delete("mark")
            if state["arrow"]:
                x1, y1, x2, y2 = state["arrow"]
                canvas.create_line(x1, y1, x2, y2, fill="#ff2d55", width=5, arrow="last",
                                   arrowshape=(22, 26, 9), tags="mark")
                if state["step"] == "arrow":
                    for cx, cy in ((x1, y1), (x2, y2)):
                        canvas.create_oval(cx - 7, cy - 7, cx + 7, cy + 7, outline="white", fill="#ff2d55", width=2, tags="mark")
            if state["box"]:
                left, top, right, bottom = state["box"]
                canvas.create_rectangle(left, top, right, bottom, outline="#3ce6ff", width=3, dash=(8, 4), tags="mark")
                if state["step"] == "box":
                    for cx, cy in ((left, top), (right, top), (left, bottom), (right, bottom)):
                        canvas.create_rectangle(cx - 6, cy - 6, cx + 6, cy + 6, outline="white", fill="#3ce6ff", tags="mark")
            canvas.tag_raise("bar")

        def box_ok() -> bool:
            box, arrow = state["box"], state["arrow"]
            return bool(box and box[2] - box[0] >= 8 and box[3] - box[1] >= 8 and arrow
                        and box[0] <= arrow[2] <= box[2] and box[1] <= arrow[3] <= box[3])

        def refresh():
            step = state["step"]
            if step == "arrow":
                hint.configure(text="1 of 3  ·  Drag an arrow to what you mean. Drag its ends to adjust it.")
                next_btn.configure(state="normal" if state["arrow"] else "disabled")
            else:
                inside = not state["box"] or box_ok()
                hint.configure(text="2 of 3  ·  Drag a box around what to send. Drag a corner to resize it."
                               if inside else "2 of 3  ·  The arrow's point must be inside the box.")
                next_btn.configure(state="normal" if box_ok() else "disabled")
            draw()

        def to_step(step):
            state["step"] = step
            canvas.itemconfigure("bar", state="normal" if step != "prompt" else "hidden")
            canvas.delete("prompt")
            if step == "prompt":
                canvas.create_window(image.width // 2, image.height // 2, window=prompt_bar, tags="prompt")
                draw()
                entry.focus_force()
                return
            refresh()

        def press(e):
            step = state["step"]
            if step == "arrow":
                if state["arrow"]:
                    x1, y1, x2, y2 = state["arrow"]
                    if math.hypot(e.x - x2, e.y - y2) <= HANDLE_RADIUS:
                        state["drag"] = "tip"
                        return
                    if math.hypot(e.x - x1, e.y - y1) <= HANDLE_RADIUS:
                        state["drag"] = "tail"
                        return
                state["arrow"], state["drag"] = (e.x, e.y, e.x, e.y), "tip"
            elif step == "box":
                if state["box"]:
                    left, top, right, bottom = state["box"]
                    for name, (cx, cy) in {"tl": (left, top), "tr": (right, top), "bl": (left, bottom), "br": (right, bottom)}.items():
                        if math.hypot(e.x - cx, e.y - cy) <= HANDLE_RADIUS:
                            state["drag"] = name
                            return
                state["box"], state["drag"] = (e.x, e.y, e.x, e.y), "br"

        def motion(e):
            x = max(0, min(image.width - 1, e.x))
            y = max(0, min(image.height - 1, e.y))
            drag = state["drag"]
            if drag == "tip":
                state["arrow"] = (*state["arrow"][:2], x, y)
            elif drag == "tail":
                state["arrow"] = (x, y, *state["arrow"][2:])
            elif drag in ("tl", "tr", "bl", "br"):
                left, top, right, bottom = state["box"]
                left, right = (x, right) if drag[1] == "l" else (left, x)
                top, bottom = (y, bottom) if drag[0] == "t" else (top, y)
                state["box"] = (left, top, right, bottom)
            refresh()

        def release(_e):
            state["drag"] = None
            if state["box"]:
                left, top, right, bottom = state["box"]
                state["box"] = (min(left, right), min(top, bottom), max(left, right), max(top, bottom))
            if state["step"] == "arrow" and state["arrow"]:
                x1, y1, x2, y2 = state["arrow"]
                if math.hypot(x2 - x1, y2 - y1) < 6:
                    state["arrow"] = None
            refresh()

        def next_step(_e=None):
            if state["step"] == "arrow" and state["arrow"]:
                to_step("box")
            elif state["step"] == "box" and box_ok():
                to_step("prompt")

        def back():
            to_step("arrow")

        def send(_e=None):
            text = entry.get().strip()
            if not text:
                entry.focus_force()
                return
            result = compose(image, state["arrow"], state["box"])
            result["prompt"] = text
            close()
            on_done(result)

        def speak():
            if not voice:
                return
            state["stop_voice"] = stop = threading.Event()
            mic_btn.configure(text="…", state="disabled")

            def work():
                try:
                    words = voice(stop)
                except Exception as e:
                    print(f"[capture] voice: {e}", file=sys.stderr)
                    words = ""

                def show():
                    if stop.is_set():
                        return
                    mic_btn.configure(text="🎤", state="normal")
                    if words:
                        entry.delete(0, "end")
                        entry.insert(0, words)

                root.after(0, show)
            threading.Thread(target=work, daemon=True).start()

        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", motion)
        canvas.bind("<ButtonRelease-1>", release)
        next_btn.configure(command=next_step)
        back_btn.configure(command=back)
        cancel_btn.configure(command=close)
        send_btn.configure(command=send)
        mic_btn.configure(command=speak)
        win.bind("<Escape>", lambda _e: close())
        win.bind("<Return>", lambda e: send() if state["step"] == "prompt" else next_step())
        to_step("arrow")
        win.lift()
        win.focus_force()
