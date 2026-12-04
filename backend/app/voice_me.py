"""Knowing it's you: whispering, other people talking nearby, and learning your voice without a setup step.

- Whispers: a whisper has no pitch and is quiet. The noise filter and the speech detector both tend to throw it away as
  background, so a whispered phrase skips the noise filter, is turned up, and is heard with a more sensitive detector.
- Other people: a phrase is checked in short overlapping slices against your voice print. Slices that clearly sound like
  someone else are silenced before the words are worked out, so a voice behind you can't land in the middle of your
  sentence. A whisper is always kept: nobody else whispers into your microphone, and a whisper doesn't sound like your
  usual voice, so the print can't judge it.
- Learning: while you hold the voice key you're the one talking, so your phrases teach it your voice. It keeps a few
  voice descriptions, and once several of them agree it takes their average as your voice print. After that, phrases
  that clearly are you keep it up to date. Only a list of numbers is kept, on this laptop, never a recording.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import numpy as np

from .voiceprint import RATE, SAME_PERSON, SOMEONE_ELSE, similar

WINDOW = 1.6  # seconds per slice: under about a second the voice print can't tell people apart
HOP = 0.8
LEARN_FROM_SECONDS = 1.5  # a phrase this long or longer can teach it your voice
LEARN_NEEDS = 6  # voice descriptions kept while learning
AGREE_NEEDS = 4  # how many of them must sound like the same person
CLEARLY_YOU = 0.6  # a phrase at least this close keeps the print up to date
UPDATE_WEIGHT = 0.05
FARTHER = 0.4  # a voice this much quieter than you, and not sounding like you, is someone across the room


def rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples.astype(np.float64) ** 2))) if samples.size else 0.0


def voicing(samples: np.ndarray) -> float:
    """The share of the sound that has a pitch (vocal cords working). Speaking is mostly pitched; whispering isn't."""
    frame = int(RATE * 0.03)
    if samples.size < frame * 4:
        return 0.0
    frames = samples[: samples.size // frame * frame].reshape(-1, frame).astype(np.float64)
    energy = np.sqrt(np.mean(frames ** 2, axis=1))
    loud = frames[energy > max(1e-4, np.percentile(energy, 60) * 0.5)]
    if not len(loud):
        return 0.0
    low, high = RATE // 400, RATE // 70  # 70–400 Hz: where a speaking voice's pitch is
    pitched = 0
    for f in loud:
        f = f - f.mean()
        spectrum = np.fft.rfft(f, n=frame * 2)
        corr = np.fft.irfft(spectrum * np.conj(spectrum))[:frame]
        if corr[0] <= 0:
            continue
        if corr[low:high].max() / corr[0] > 0.45:
            pitched += 1
    return pitched / len(loud)


def is_whisper(samples: np.ndarray) -> bool:
    """Quiet and without pitch. A loud phrase is never a whisper, however breathy."""
    return samples.size >= RATE * 0.3 and rms(samples) < 0.03 and voicing(samples) < 0.3


def level(samples: np.ndarray, target: float = 0.07, most: float = 30.0) -> np.ndarray:
    """Turned up (or down) to a steady loudness, so a whisper is heard as well as a normal voice."""
    now = rms(samples)
    if now < 1e-5:
        return samples
    gain = min(most, target / now)
    return np.clip(samples * gain, -1.0, 1.0).astype(np.float32)


def only_me(samples: np.ndarray, hearing) -> tuple[np.ndarray, float]:
    """The phrase with slices that are clearly someone else silenced, and the share of it kept. Slices too short or too
    quiet to judge are kept: dropping your own words is the worse mistake."""
    if not hearing.mine or samples.size < RATE * WINDOW:
        return samples, 1.0
    size, hop = int(RATE * WINDOW), int(RATE * HOP)
    starts = list(range(0, samples.size - size + 1, hop))
    if starts[-1] + size < samples.size:
        starts.append(samples.size - size)
    loud = [rms(samples[s:s + size]) for s in starts]
    yours: list[float] = []
    verdicts: list[bool | None] = []
    for s, how_loud in zip(starts, loud):
        piece = samples[s:s + size]
        if is_whisper(piece):
            verdicts.append(True)
            continue
        found = hearing.print_of(piece)
        if found is None:
            verdicts.append(None)
            continue
        score = similar(found, hearing.mine)
        if score >= SAME_PERSON:
            yours.append(how_loud)
        verdicts.append(score)
    your_level = max(yours) if yours else max(loud)
    keep = np.zeros(samples.size, dtype=bool)
    for s, how_loud, verdict in zip(starts, loud, verdicts):
        if verdict is None or verdict is True:
            mine = True
        else:
            mine = verdict >= SOMEONE_ELSE and not (verdict < SAME_PERSON - 0.1 and how_loud < your_level * FARTHER)
        if mine:
            keep[s:s + size] = True
    if keep.all():
        return samples, 1.0
    return np.where(keep, samples, 0.0).astype(np.float32), float(keep.mean())


class Learner:
    """Learns your voice from the phrases you say while holding the voice key, and keeps it current."""

    def __init__(self, hearing, path: Path) -> None:
        self.hearing = hearing
        self.path = path
        self._lock = threading.Lock()
        self.learned_now = False  # True once, when it first learns your voice, so the voice box can say so
        try:
            self.seen: list[list[float]] = json.loads(path.read_text("utf-8"))["seen"]
        except (OSError, ValueError, KeyError):
            self.seen = []

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"seen": self.seen[-LEARN_NEEDS * 2:], "at": time.time()}), "utf-8")
        except OSError:
            pass

    def observe(self, samples: np.ndarray) -> None:
        if samples.size < RATE * LEARN_FROM_SECONDS or rms(samples) < 0.008 or is_whisper(samples):
            return
        found = self.hearing.print_of(samples)
        if found is None:
            return
        with self._lock:
            if self.hearing.mine:
                if similar(found, self.hearing.mine) >= CLEARLY_YOU:
                    updated = (1 - UPDATE_WEIGHT) * np.asarray(self.hearing.mine) + UPDATE_WEIGHT * np.asarray(found)
                    self.hearing.adopt(updated.tolist())
                return
            self.seen = (self.seen + [found])[-LEARN_NEEDS * 2:]
            self._save()
            if len(self.seen) < LEARN_NEEDS:
                return
            # The biggest group that sounds like one person is you: someone talking nearby is in only a few of them.
            groups = [[o for o in self.seen if similar(o, s) >= SAME_PERSON] for s in self.seen]
            best = max(groups, key=len)
            if len(best) >= AGREE_NEEDS:
                self.hearing.adopt(np.mean(np.asarray(best), axis=0).tolist())
                self.seen = []
                self._save()
                self.learned_now = True

    def forget(self) -> None:
        with self._lock:
            self.seen = []
            self.path.unlink(missing_ok=True)
