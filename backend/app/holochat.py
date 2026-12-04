"""The little chat box that pops up when you tap the hologram (Tkinter, on its own thread).

Type a message and press Enter to send it to the agent (exactly like the chat in Shared Canvas);
Esc or clicking elsewhere closes it. Its window title contains "Shared Canvas", so typing in it
never counts as taking over from the agent.
"""
from __future__ import annotations

import queue
import sys
import threading

BOX_W = 320


class ChatBox:
    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self.on_send = None
        self.on_quiet = None

    def open(self, x: int, y: int, placeholder: str, on_send, on_quiet=None) -> None:
        """Show the box with its bottom-left corner near (x, y) (physical screen pixels). on_quiet is
        called when someone starts typing or the box closes, so listening stops."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._main, name="holochat", daemon=True)
            self._thread.start()
        self._q.put(("open", int(x), int(y), placeholder, on_send, on_quiet))

    def close(self) -> None:
        self._q.put(("close",))

    def _main(self) -> None:
        try:
            import tkinter as tk
        except ImportError:
            print("[holochat] tkinter isn't available", file=sys.stderr)
            return
        root = tk.Tk()
        root.withdraw()
        win = tk.Toplevel(root)
        win.withdraw()
        win.title("Shared Canvas chat")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg="#3ce6ff")  # 1 px cyan frame
        inner = tk.Frame(win, bg="#0e1a26", padx=10, pady=8)
        inner.pack(padx=1, pady=1, fill="both")
        hint = tk.Label(inner, text="", bg="#0e1a26", fg="#8fdcef", font=("Segoe UI", 9), anchor="w")
        hint.pack(fill="x")
        entry = tk.Entry(inner, width=34, bg="#13283a", fg="#e8fbff", insertbackground="#3ce6ff",
                         relief="flat", font=("Segoe UI", 11), highlightthickness=1,
                         highlightbackground="#25506a", highlightcolor="#3ce6ff")
        entry.pack(fill="x", pady=(4, 0), ipady=4)
        state = {"open": False}

        def quiet(_event=None):
            if self.on_quiet:
                self.on_quiet()

        def hide(_event=None):
            state["open"] = False
            quiet()
            win.withdraw()

        def send(_event=None):
            text = entry.get().strip()
            if text and self.on_send:
                try:
                    self.on_send(text)
                except Exception as e:
                    print(f"[holochat] {e}", file=sys.stderr)
            entry.delete(0, "end")
            hide()

        def focus_lost(_event=None):
            win.after(150, lambda: hide() if state["open"] and win.focus_get() is None else None)

        entry.bind("<Return>", send)
        entry.bind("<Escape>", hide)
        entry.bind("<Key>", quiet, add="+")
        win.bind("<FocusOut>", focus_lost)

        def poll():
            try:
                while True:
                    cmd = self._q.get_nowait()
                    if cmd[0] == "open":
                        _, x, y, placeholder, on_send, on_quiet = cmd
                        self.on_send, self.on_quiet = on_send, on_quiet
                        hint.configure(text=f"{placeholder}   ·   Enter to send, Esc to close")
                        win.update_idletasks()
                        h = win.winfo_reqheight()
                        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
                        gx = min(max(8, x), sw - BOX_W - 8)
                        gy = min(max(8, y - h), sh - h - 8)
                        win.geometry(f"{BOX_W}x{h}+{gx}+{gy}")
                        win.deiconify()
                        win.lift()
                        win.focus_force()
                        entry.focus_set()
                        state["open"] = True
                    elif cmd[0] == "close":
                        hide()
            except queue.Empty:
                pass
            root.after(50, poll)

        poll()
        root.mainloop()
