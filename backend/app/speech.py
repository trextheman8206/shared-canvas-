"""Local speech-to-text for the voice button, used when the browser has no working recogniser.
Runs faster-whisper on this machine (nothing is sent anywhere); optional — without it the
endpoint explains how to enable it."""
from __future__ import annotations

import os
import importlib.util
import re
import threading
import time

MODEL_NAME = "base.en"  # quick, for typing with your voice
CAREFUL_MODEL = "small.en"  # for notes, where getting names and words right matters more than a second
IDLE_SECONDS = 900  # then its memory goes back, and it reloads in a second or two when next needed
NOT_SPEECH = re.compile(r"^[\s\W]*$|^[\[(*].*[\])*]$|^(thanks? for watching|thank you for watching|subscribe)[.!]*$", re.I)  # what it writes for silence or music
_model = None
_careful = None
_last_used = 0.0
_lock = threading.Lock()


def available() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def _decode(path: str):
    """Any browser recording (webm/opus, ogg, mp4, wav) -> 16 kHz mono float32 samples, via the
    bundled ffmpeg (faster-whisper's own PyAV decoding breaks on newer PyAV releases)."""
    import subprocess

    import imageio_ffmpeg
    import numpy as np
    out = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-i", path,
                          "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.decode(errors="replace").strip() or "couldn't decode the recording")
    return np.frombuffer(out.stdout, dtype=np.float32)


def _load():
    global _model, _last_used
    from faster_whisper import WhisperModel
    if _model is None:  # one model, loaded on first use (downloads it the first time)
        _model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", cpu_threads=max(2, (os.cpu_count() or 4) - 1))
    _last_used = time.monotonic()
    return _model


def _load_careful():
    global _careful, _last_used
    from faster_whisper import WhisperModel
    if _careful is None:
        try:
            _careful = WhisperModel(CAREFUL_MODEL, device="cpu", compute_type="int8", cpu_threads=max(2, (os.cpu_count() or 4) - 1))
        except Exception:
            return _load()  # not downloaded and no internet: the quick one still works
    _last_used = time.monotonic()
    return _careful


def warm() -> None:
    """Loads it now, if it isn't already, so it's ready when the words arrive."""
    if available():
        with _lock:
            _load()


def rest() -> None:
    """Gives the memory back when nothing has needed it for a while."""
    global _model, _careful
    if (_model is not None or _careful is not None) and time.monotonic() - _last_used > IDLE_SECONDS and _lock.acquire(blocking=False):
        try:
            _model = _careful = None
        finally:
            _lock.release()


WHISPER_VAD = {"threshold": 0.2, "min_silence_duration_ms": 400, "speech_pad_ms": 300}  # the speech detector, made sensitive enough for a whisper


def transcribe_parts(samples, hint: str = "", careful: bool = False, quiet: bool = False) -> list[tuple[float, float, str]]:
    """16 kHz float samples -> (start second, end second, words) for each thing said. hint: names it should expect.
    quiet: a whisper, so the speech detector mustn't take it for background and drop it."""
    hint = hint[-200:]  # cut short: a long one costs time on every phrase
    if not available():
        raise RuntimeError("local speech-to-text isn't installed")
    if samples.size < 1600:
        return []
    detector = {"vad_parameters": WHISPER_VAD} if quiet else {}
    with _lock:
        if careful:  # a bigger model, and it weighs several guesses: slower, and much better with names
            segments, _ = _load_careful().transcribe(samples, beam_size=2, vad_filter=True, condition_on_previous_text=False, initial_prompt=hint or None, **detector)
        else:
            segments, _ = _load().transcribe(samples, beam_size=2 if quiet else 1, vad_filter=True, condition_on_previous_text=False, initial_prompt=hint or None, **detector)
        return [(s.start, s.end, s.text.strip()) for s in segments if not NOT_SPEECH.match(s.text.strip())]


def transcribe(path: str) -> str:
    if not available():
        raise RuntimeError("local speech-to-text isn't installed — use Chrome or Edge for the mic, "
                           "or install it with: pip install faster-whisper")
    audio = _decode(path)
    if audio.size < 1600:  # under 0.1 s: nothing was said
        return ""
    with _lock:
        segments, _ = _load().transcribe(audio, beam_size=1, vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()
