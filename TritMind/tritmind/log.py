"""A tiny event log so every part of TritMind can "think out loud".

Every module receives a ``log`` callable with the signature::

    log(who: str, text: str, kind: str = "info", **data)

``Log`` prints a one-line, emoji-tagged message (when ``verbose``), keeps the last
records in memory, and forwards each record to subscribed listeners - the notebook
UI and the HTTP server use that to stream progress.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Any, Callable

LogFn = Callable[..., Any]

ICONS = {
    "info": "•",
    "think": "💭",
    "tool": "🔧",
    "code": "👨‍💻",
    "test": "🧪",
    "error": "❌",
    "success": "✅",
    "learn": "📚",
    "emotion": "🎭",
    "council": "⚔️",
    "video": "📺",
    "vision": "👁️",
    "memory": "🧠",
    "warn": "⚠️",
    "brain": "⚡",
    "gut": "🔺",
}


class Log:
    """Callable event log. ``log("coder", "running tests", "test")``."""

    def __init__(self, verbose: bool = True, max_records: int = 5000, stream: Any = None):
        self.verbose = verbose
        self.max_records = max_records
        self.stream = stream
        self.records: list[dict] = []
        self.listeners: list[Callable[[dict], None]] = []
        self._lock = threading.Lock()

    def __call__(self, who: str, text: Any, kind: str = "info", **data: Any) -> dict:
        rec = {"t": time.time(), "who": str(who), "kind": str(kind), "text": str(text), **data}
        with self._lock:
            self.records.append(rec)
            if len(self.records) > self.max_records:
                del self.records[: len(self.records) - self.max_records]
            listeners = list(self.listeners)
        if self.verbose:
            self._print(self.format(rec))
        for fn in listeners:
            try:
                fn(rec)
            except Exception:  # a broken listener must never break the AI
                pass
        return rec

    def _print(self, line: str) -> None:
        stream = self.stream or sys.stdout
        try:
            print(line, file=stream, flush=True)
        except UnicodeEncodeError:  # e.g. a Windows console without UTF-8
            enc = getattr(stream, "encoding", None) or "ascii"
            print(line.encode(enc, "replace").decode(enc, "replace"), file=stream, flush=True)

    @staticmethod
    def format(rec: dict) -> str:
        icon = ICONS.get(rec.get("kind", "info"), "•")
        return f"{icon} [{rec.get('who', '?')}] {rec.get('text', '')}"

    def subscribe(self, fn: Callable[[dict], None]) -> Callable[[], None]:
        """Register ``fn(record)``; returns a function that unsubscribes it."""
        with self._lock:
            self.listeners.append(fn)

        def unsubscribe() -> None:
            with self._lock:
                if fn in self.listeners:
                    self.listeners.remove(fn)

        return unsubscribe

    def tail(self, n: int = 20, kind: str | None = None) -> list[dict]:
        with self._lock:
            recs = [r for r in self.records if kind is None or r["kind"] == kind]
        return recs[-n:]

    def clear(self) -> None:
        with self._lock:
            self.records.clear()


def null_log(who: str, text: Any = "", kind: str = "info", **data: Any) -> None:
    """A log that does nothing (the default when a module is given ``log=None``)."""
    return None


def ensure_log(log: LogFn | None) -> LogFn:
    return log if log is not None else null_log
