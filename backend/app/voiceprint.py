"""Hearing the right person: takes background noise out of a recording, and tells voices apart.

Both run on this computer. A voice print is a list of numbers describing how someone sounds, not a recording, and it's
kept only on this computer. The two small models download the first time they're needed, and are checked against
these fingerprints so a changed file is never run.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

import numpy as np

RATE = 16000
BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
MODELS = {
    "noise": (f"{BASE}/speech-enhancement-models/gtcrn_simple.onnx", "gtcrn_simple.onnx", "e77603ac0c23dac3227dd2d7135b3a585cbee2679048aecfa886657d3ae1b534"),
    "voices": (f"{BASE}/speaker-recongition-models/nemo_en_titanet_small.onnx", "voices.onnx", "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e"),
}
SAME_PERSON = 0.45  # measured on 70 recordings of 7 real people: at this, the same person passes about 99% of the time, and someone else about 0.1%
SOMEONE_ELSE = 0.25  # a noisy room makes your own voice score lower, so only below this is it surely someone else. Dropping your words is the worse mistake
SHORTEST_SECONDS = 0.8  # under this there's too little to tell who it is
# In a conversation, short phrases sound less like the same person than a long recording does, so one person was getting
# split into several. A phrase joins the closest person unless it's clearly someone else, and only a long one can be someone new.
JOIN = 0.38
NEW_PERSON_BELOW = 0.30  # measured: different voices scored 0.15 to 0.27, the same voice 0.53 to 0.89
NEW_PERSON_SECONDS = 1.6
MERGE = 0.42  # at the end, two "people" this alike are one
IDLE_SECONDS = 900


def similar(a, b) -> float:
    a, b = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


class Hearing:
    def __init__(self, models: Path, print_path: Path) -> None:
        self.models = models
        self.print_path = print_path
        self._noise = self._voices = None
        self._lock = threading.Lock()
        self.last_used = 0.0
        self.problem = ""
        self.mine: list[float] | None = None
        try:
            self.mine = json.loads(print_path.read_text("utf-8"))["print"]
        except (OSError, ValueError, KeyError):
            pass

    def available(self) -> bool:
        import importlib.util
        return importlib.util.find_spec("sherpa_onnx") is not None

    def _file(self, kind: str) -> Path:
        url, name, fingerprint = MODELS[kind]
        path = self.models / name
        if path.exists():
            return path
        import httpx
        self.models.mkdir(parents=True, exist_ok=True)
        got = httpx.get(url, follow_redirects=True, timeout=180)
        got.raise_for_status()
        if hashlib.sha256(got.content).hexdigest() != fingerprint:
            raise RuntimeError("The voice model that downloaded wasn't the expected file, so it wasn't used.")
        part = path.with_suffix(".part")
        part.write_bytes(got.content)
        part.replace(path)
        return path

    def _denoiser(self):
        if self._noise is None:
            import sherpa_onnx
            config = sherpa_onnx.OfflineSpeechDenoiserConfig(model=sherpa_onnx.OfflineSpeechDenoiserModelConfig(gtcrn=sherpa_onnx.OfflineSpeechDenoiserGtcrnModelConfig(model=str(self._file("noise"))), num_threads=2))
            self._noise = sherpa_onnx.OfflineSpeechDenoiser(config)
        return self._noise

    def _extractor(self):
        if self._voices is None:
            import sherpa_onnx
            self._voices = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self._file("voices")), num_threads=2))
        return self._voices

    def warm(self) -> None:
        if self.available():
            with self._lock:
                self.last_used = time.monotonic()
                self._denoiser()
                if self.mine:
                    self._extractor()

    def clean(self, samples: np.ndarray) -> np.ndarray:
        """The same speech with less of the room in it. If that can't run, the recording is used as it is."""
        if not samples.size or not self.available():
            return samples
        try:
            with self._lock:
                self.last_used = time.monotonic()
                found = self._denoiser().run(samples.astype(np.float32), RATE)
            self.problem = ""
            return np.asarray(found.samples, dtype=np.float32)
        except Exception as e:
            self.problem = str(e)[:200]
            return samples

    def print_of(self, samples: np.ndarray) -> list[float] | None:
        if samples.size < RATE * SHORTEST_SECONDS or not self.available():
            return None
        try:
            with self._lock:
                self.last_used = time.monotonic()
                extractor = self._extractor()
                stream = extractor.create_stream()
                stream.accept_waveform(RATE, samples.astype(np.float32))
                stream.input_finished()
                if not extractor.is_ready(stream):
                    return None
                return list(map(float, extractor.compute(stream)))
        except Exception as e:
            self.problem = str(e)[:200]
            return None

    def is_me(self, samples: np.ndarray) -> bool | None:
        """True or False, or None if there's no voice print yet or too little to tell."""
        if not self.mine:
            return None
        found = self.print_of(samples)
        return None if found is None else similar(found, self.mine) >= SOMEONE_ELSE

    def learn(self, samples: np.ndarray) -> None:
        """From a recording of the person reading: several pieces averaged, so one odd moment doesn't count for much."""
        size = RATE * 3
        pieces = [samples[i:i + size] for i in range(0, max(1, samples.size - size + 1), size)]
        prints = [p for p in (self.print_of(piece) for piece in pieces) if p]
        if not prints:
            raise ValueError("That was too short or too quiet to learn from. Try again and read for the whole time.")
        self.mine = np.mean(np.asarray(prints), axis=0).tolist()
        self.print_path.parent.mkdir(parents=True, exist_ok=True)
        self.print_path.write_text(json.dumps({"print": self.mine, "at": time.time()}), "utf-8")

    def adopt(self, voice: list[float]) -> None:
        """Takes this as your voice print (learned from your dictation, or kept up to date by it)."""
        self.mine = list(map(float, voice))
        self.print_path.parent.mkdir(parents=True, exist_ok=True)
        self.print_path.write_text(json.dumps({"print": self.mine, "at": time.time()}), "utf-8")

    def forget(self) -> None:
        self.mine = None
        self.print_path.unlink(missing_ok=True)
        self.print_path.with_name("learning.json").unlink(missing_ok=True)

    def rest(self) -> None:
        """Gives the memory back when nothing has needed it for a while."""
        if (self._noise or self._voices) and time.monotonic() - self.last_used > IDLE_SECONDS:
            with self._lock:
                self._noise = self._voices = None


class People:
    """Telling apart the other people in one conversation, without knowing who they are: same-sounding phrases go together."""

    def __init__(self, known: list[dict] | None = None) -> None:
        self.known = known or []

    def who(self, voice: list[float] | None, seconds: float = 99.0) -> int:
        """Which person this is, counting from 1. A phrase too short to tell goes with the last person heard."""
        if voice is None:
            return self.known[-1]["n"] if self.known else 1
        scored = [(similar(voice, k["print"]), i) for i, k in enumerate(self.known)]
        best = max(scored)[0] if scored else -1.0
        if scored and (best >= NEW_PERSON_BELOW or seconds < NEW_PERSON_SECONDS):  # unsure (under JOIN) still joins: one person split in two was the problem
            found = self.known[max(scored)[1]]
            found["seen"] += 1
            found["print"] = ((np.asarray(found["print"]) * (found["seen"] - 1) + np.asarray(voice)) / found["seen"]).tolist()
            self.known.append(self.known.pop(max(scored)[1]))  # most recent last
            return found["n"]
        n = max((k["n"] for k in self.known), default=0) + 1
        self.known.append({"n": n, "print": voice, "seen": 1})
        return n

    def merge(self) -> dict[int, int]:
        """Looking back over the whole conversation: people who sound alike are one, and someone heard only once goes with
        whoever they sound most like. Returns old number -> new number."""
        mapping = {k["n"]: k["n"] for k in self.known}
        while len(self.known) > 1:
            pairs = [(similar(a["print"], b["print"]), i, j) for i, a in enumerate(self.known) for j, b in enumerate(self.known) if i < j]
            score, i, j = max(pairs)
            lonely = min(range(len(self.known)), key=lambda x: self.known[x]["seen"])
            if score < MERGE:
                if self.known[lonely]["seen"] > 1:
                    break
                # One phrase on its own is more likely an odd moment than a new person.
                i = lonely
                j = max((x for x in range(len(self.known)) if x != lonely), key=lambda x: similar(self.known[lonely]["print"], self.known[x]["print"]))
            keep, gone = sorted((self.known[i], self.known[j]), key=lambda k: k["n"])
            total = keep["seen"] + gone["seen"]
            keep["print"] = ((np.asarray(keep["print"]) * keep["seen"] + np.asarray(gone["print"]) * gone["seen"]) / total).tolist()
            keep["seen"] = total
            self.known.remove(gone)
            for old, new in mapping.items():
                if new == gone["n"]:
                    mapping[old] = keep["n"]
        # Numbered 1, 2, 3 again, in the order they were first heard.
        order = {n: i + 1 for i, n in enumerate(sorted({v for v in mapping.values()}))}
        for k in self.known:
            k["n"] = order[k["n"]]
        return {old: order[new] for old, new in mapping.items()}
