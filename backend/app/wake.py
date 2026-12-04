"""Say "Hey Loona", "Hi Nova" or "What's up, <any agent's name>" to start a voice call with that agent.

When it's switched on (Settings → Voice), the microphone is listened to on this laptop only. Nothing is recorded or kept:
each short burst of sound is turned into words here, checked for a greeting and an agent's name, and thrown away. Only
short bursts are looked at (a greeting is short), so talking in the room or a video playing costs little. It stops
listening while you're already in a call or holding a voice key, so it never hears itself.
"""
from __future__ import annotations

import difflib
import queue
import re
import threading
import time
from typing import Callable

import numpy as np

from .voiceprint import RATE

SHORTEST, LONGEST = 0.35, 4.0  # seconds: a greeting, maybe with a few words after it
GREETING = re.compile(
    r"^\W*(?:(?:hey|hi|hello|hiya|yo|okay|ok|oi|good (?:morning|afternoon|evening))\b|what'?s up\b|whats up\b|sup\b)"
    r"[\s,.!?-]*(?:there\s+)?(?P<name>[\w'’-]+)\b[\s,.!?]*(?P<rest>.*)$", re.I)


def match(text: str, names: list[str]) -> tuple[str, str] | None:
    """('Loona', 'open Blender') for "Hey Luna, open Blender." Speech-to-text often spells odd names a bit wrong."""
    found = GREETING.match((text or "").strip())
    if not found or not names:
        return None
    heard = re.sub(r"[^\w]", "", found["name"]).lower()
    lowered = {n.lower(): n for n in names}
    if heard in lowered:
        return lowered[heard], found["rest"].strip()
    close = difflib.get_close_matches(heard, list(lowered), n=1, cutoff=0.6)
    if close and len(heard) >= 3 and heard[0] == close[0][0]:
        return lowered[close[0]], found["rest"].strip()
    return None


class WakeListener:
    def __init__(self, transcribe: Callable[[np.ndarray, str], str], names: Callable[[], list[str]],
                 on_wake: Callable[[str, str], None], paused: Callable[[], bool]) -> None:
        self.transcribe, self.names, self.on_wake, self.paused = transcribe, names, on_wake, paused
        self._stream = None
        self._phrases: queue.Queue = queue.Queue(maxsize=4)
        self._worker: threading.Thread | None = None
        self._cutter = None
        self.problem = ""
        self.checked = 0       # bursts turned into words, for the figures
        self.busy_seconds = 0.0

    @property
    def on(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        if self._stream is not None:
            return
        from . import speech
        from .voice_notes import Phrases
        if not speech.available():
            self.problem = "Speech-to-text isn't installed"
            return
        import sounddevice
        self._cutter = Phrases(lowest=0.006, pause=0.45)
        was_paused = False

        def arrived(data, frames, when, status):
            nonlocal was_paused
            if self.paused():
                if not was_paused:  # start fresh afterwards (once, not 20 times a second all through a call)
                    was_paused, self._cutter = True, Phrases(lowest=0.006, pause=0.45)
                return
            was_paused = False
            found = self._cutter.feed(data[:, 0].copy(), time.time())
            if found is not None and SHORTEST <= found[1].size / RATE <= LONGEST:
                try:
                    self._phrases.put_nowait(found[1])
                except queue.Full:  # a lot of talking: the oldest bursts go, greetings come in their own pause
                    pass
        try:
            self._stream = sounddevice.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=RATE // 20, callback=arrived)
            self._stream.start()
            self.problem = ""
        except Exception as e:
            self._stream = None
            self.problem = f"The microphone isn't working: {str(e)[:100]}"
            return
        self._worker = threading.Thread(target=self._work, daemon=True)
        self._worker.start()

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
            self._phrases.put(None)

    def _work(self) -> None:
        while (samples := self._phrases.get()) is not None:
            if self.paused():
                continue
            names = self.names()
            started = time.perf_counter()
            try:
                text = self.transcribe(samples, "Hey " + ". Hi ".join(names) + "." if names else "")
            except Exception as e:
                self.problem = str(e)[:200]
                continue
            self.checked += 1
            self.busy_seconds += time.perf_counter() - started
            if (found := match(text, names)) and not self.paused():
                try:
                    self.on_wake(*found)
                except Exception as e:
                    self.problem = str(e)[:200]
