"""Live view of the screen while the AI is using the computer.

Models read pictures, not video, so "live" works like this: once a second this watches the screen
for changes, and when it changed while the model was thinking, the agent gives the model a new
screenshot at its next step instead of letting it act on an old one. It keeps no pictures at all:
each frame is reduced to a tiny brightness fingerprint and thrown away straight after.
"""
from __future__ import annotations

import os
import threading
import time

INTERVAL = 1.0
CHANGE_LEVEL = 3.0  # average brightness difference (0-255) that counts as the screen having changed
FINGERPRINT_SIZE = (64, 36)


def fingerprint(image) -> bytes:
    """Ignores the outer edge, where the app's own glow animates."""
    w, h = image.size
    inner = image.crop((w // 20, h // 20, w - w // 20, h - h // 20))
    return inner.convert("L").resize(FINGERPRINT_SIZE).tobytes()


def difference(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(a))


class LiveView:
    def __init__(self, grab=None) -> None:
        self._grab = grab or self._grab_screen
        self._stop: threading.Event | None = None
        self._last: bytes | None = None
        self.changed_at = 0.0

    @staticmethod
    def _grab_screen():
        import mss
        from PIL import Image
        with mss.mss() as sct:  # no capture guard: hiding the overlay every second would make it flicker
            raw = sct.grab(sct.monitors[1])
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    def observe(self) -> None:
        current = fingerprint(self._grab())
        if self._last is not None and difference(self._last, current) >= CHANGE_LEVEL:
            self.changed_at = time.monotonic()
        self._last = current

    def _watch(self, stop: threading.Event) -> None:
        while not stop.wait(INTERVAL):
            try:
                self.observe()
            except Exception:
                return  # the agent still gets its normal screenshots after every action

    def start(self) -> None:
        if self._stop is None and not os.environ.get("CW_NO_LIVEVIEW"):
            self._stop = threading.Event()
            threading.Thread(target=self._watch, args=(self._stop,), name="liveview", daemon=True).start()

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
            self._stop = None
        self._last = None
        self.changed_at = 0.0

    def changed_since(self, moment: float) -> bool:
        return self.changed_at > moment
