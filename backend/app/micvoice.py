"""The laptop's microphone, for the hologram and the arrow tool: listen once, return the words.

Audio stays in memory and in one temporary file that is deleted as soon as it has been turned into
text on this machine (nothing is sent anywhere).
"""
from __future__ import annotations

import importlib.util
import os
import tempfile
import threading
import time
import wave

from . import speech

RATE = 16000
SPEECH_LEVEL = 0.018
QUIET_SECONDS = 1.4
NOTHING_SAID_SECONDS = 8.0
MAX_SECONDS = 30.0


def available() -> bool:
    return speech.available() and importlib.util.find_spec("sounddevice") is not None


def record(stop: threading.Event) -> bytes:
    """16-bit mono PCM until the speaker goes quiet, nothing is said, or stop is set."""
    import numpy as np
    import sounddevice
    chunks: list = []
    heard, started, quiet_since = False, time.monotonic(), time.monotonic()
    with sounddevice.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=RATE // 10) as stream:
        while not stop.is_set():
            block, _ = stream.read(RATE // 10)
            chunks.append(block.copy())
            now = time.monotonic()
            if float(np.sqrt(np.mean(block ** 2))) > SPEECH_LEVEL:
                heard, quiet_since = True, now
            if (heard and now - quiet_since > QUIET_SECONDS) or (not heard and now - started > NOTHING_SAID_SECONDS) \
                    or now - started > MAX_SECONDS:
                break
    if not heard or stop.is_set() or not chunks:
        return b""
    samples = np.clip(np.concatenate(chunks), -1, 1)
    return (samples * 32767).astype("int16").tobytes()


def listen(stop: threading.Event) -> str:
    """Blocking: returns what was said, or "" if nothing was (or stop was set)."""
    pcm = record(stop)
    if not pcm:
        return ""
    handle, path = tempfile.mkstemp(suffix=".wav")
    os.close(handle)
    try:
        with wave.open(path, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(RATE)
            out.writeframes(pcm)
        return speech.transcribe(path)
    finally:
        os.unlink(path)
