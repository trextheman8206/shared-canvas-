"""How far along a picture, video or voice is, as a percent, for whoever asked: the laptop's window, the phone, or the tool.

Workers report from their own threads with set(); what's sent goes out about four times a second at most, only when it
changed, and it never goes backwards. Leaving the `async with` sends 100% (or the error).
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Awaitable, Callable

Send = Callable[[dict], Awaitable[None]]
EVERY = 0.25


class Job:
    def __init__(self, send: Send | None, kind: str, label: str, width: int | None = None, height: int | None = None) -> None:
        self.id = uuid.uuid4().hex[:10]
        self.kind, self.label = kind, " ".join(str(label).split())[:80]
        self.width, self.height = width, height  # its shape, so the chat's placeholder is the size of what's coming
        self.percent, self.text = 0.0, "Starting"
        self._send, self._sent, self._task = send, None, None
        self._pace: tuple[float, float] | None = None  # (started, typical seconds): an estimate for makers that don't say

    def pace(self, typical_seconds: float, text: str | None = None) -> None:
        """For a maker that doesn't report how far along it is (ChatGPT's and Gemini's pictures and videos): the percent
        climbs with the time it usually takes, slowing as it nears the end, and never claims to be done."""
        import time
        self._pace = (time.monotonic(), max(5.0, float(typical_seconds)))
        if text:
            self.text = str(text)[:160]

    def set(self, percent: float | None = None, text: str | None = None) -> None:
        """From any thread. None keeps the percent where it is."""
        if percent is not None:
            self.percent = max(self.percent, min(99.0, float(percent)))
        if text:
            self.text = str(text)[:160]

    def span(self, start: float, end: float) -> Callable[..., None]:
        """A part of the job: f from 0 to 1 becomes start..end percent."""
        return lambda f, text=None: self.set(start + (end - start) * max(0.0, min(1.0, f)), text)

    def message(self, done: bool = False, error: str | None = None) -> dict:
        return {"type": "media_progress", "id": self.id, "kind": self.kind, "label": self.label, "text": error or self.text,
                "percent": 100 if done and not error else round(self.percent), "done": done, "error": error,
                "width": self.width, "height": self.height, "estimate": self._pace is not None}

    def _paced(self) -> None:
        if self._pace:
            import math
            import time
            started, typical = self._pace
            self.set(95 * (1 - math.exp(-1.6 * (time.monotonic() - started) / typical)))

    async def push(self, done: bool = False, error: str | None = None) -> None:
        if not self._send:
            return
        snapshot = (round(self.percent), self.text, done, error)
        if snapshot == self._sent:
            return
        self._sent = snapshot
        try:
            await self._send(self.message(done, error))
        except Exception:
            pass  # a closed window doesn't stop the job

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(EVERY)
            self._paced()
            await self.push()

    async def __aenter__(self) -> "Job":
        await self.push()
        self._task = asyncio.create_task(self._loop())
        return self

    async def __aexit__(self, kind, error, trace) -> None:
        if self._task:
            self._task.cancel()
        if isinstance(error, asyncio.CancelledError):
            await self.push(True, "Stopped")
        else:
            await self.push(True, str(error)[:200] if error else None)
