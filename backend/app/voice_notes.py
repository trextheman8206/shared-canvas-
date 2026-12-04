"""Voice Notes: a written record of a conversation, saying who said what, wherever it happens.

Your microphone and whatever your computer is playing are listened to separately. So on a Discord or WhatsApp call
your friends are told apart from you whatever app you use, and with your voice print the people in the room are too.
Sound goes straight to text on this computer and is then thrown away: only the words are kept.

It only ever runs when you start it, and a card stays on screen the whole time so it can't be left on by accident.
"""
from __future__ import annotations

import difflib
import json
import queue
import re
import shutil
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import numpy as np

from . import speech
from .voiceprint import RATE, SAME_PERSON, People, similar

NOTE_ID = re.compile(r"[a-f0-9]{12}")
LONGEST_PHRASE = 20.0
PAUSE_SECONDS = 0.9
BEFORE_SECONDS = 0.4
SHORTEST_SPEECH = 0.3
ECHO_SECONDS = 12.0
MAX_LINES_RETURNED = 400
RECENT_LINES = 40
NEAR_SECONDS = 300  # what's said around a line belongs with it, but not from another conversation days later
STOP_WORDS = set("else a an and are at be but by can did do does for from had has have he her him his how i if in is it its me my of on or our said say says she so someone tell that the their them they this to told us was we were what when where which who whom why will with you your friend friends remember forgot forget again please".split())
MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
OTHERS_ASKED = re.compile(r"\b(my friends?|someone else|they|he|she|them|him|her|others?|the other)\b", re.I)
ME_ASKED = re.compile(r"\b(did i|i said|i say|what i|was i|i told|have i|had i)\b", re.I)


# "My name is Sam", "call me Sam", "I'm Sam." Only when it's plainly an introduction, so "I'm tired" names nobody.
NAME_WORD = r"([A-Z][a-zA-Z'\-]{1,24})"
# The words around a name can be any case, but the name itself has to have its capital.
INTRODUCTIONS = [re.compile(rf"(?i:\bmy name(?:'s| is))\s+{NAME_WORD}"), re.compile(rf"(?i:\b(?:you can |just |they )?call me)\s+{NAME_WORD}"), re.compile(rf"(?i:\bthis is)\s+{NAME_WORD}\s+(?i:speaking|here|talking)\b"),
                 re.compile(rf"(?:^|[.!?]\s+|(?i:\b(?:hi|hello|hey)[,.]?\s+))(?i:i'm|i am)\s+{NAME_WORD}(?=\s*(?:[.,!?]|$|and\b|by the way))")]
NOT_NAMES = set("Not Sorry Sure Fine Good Okay Ok Here There Back Done Ready Tired Happy Sad Going So Just Really Very Glad New Late Busy The An In On At From With Later Today Tomorrow Maybe Anytime Now Thanks".split())


def name_in(text: str) -> str:
    """The name someone just introduced themselves with, or nothing."""
    for pattern in INTRODUCTIONS:
        if (found := pattern.search(text)) and found.group(1) not in NOT_NAMES:
            return found.group(1)
    return ""


def label_of(who: str, names: dict, people_count: int = 1) -> str:
    if who in names:
        return names[who]
    if who == "you":
        return "You"
    number = who.removeprefix("person")
    return f"Person {number}"


def nice_time(at: float) -> str:
    moment = datetime.fromtimestamp(at)
    return moment.strftime("%b ") + str(moment.day) + moment.strftime(", %I:%M %p").replace(" 0", " ")


def dates_in(question: str, today: datetime | None = None) -> list:
    """'on the 7th', 'yesterday', 'November 7', 'last Monday': the days being asked about, always in the past."""
    today = (today or datetime.now()).date()
    text = question.lower()
    found = []
    if "today" in text or "this morning" in text or "earlier" in text:
        found.append(today)
    if "yesterday" in text or "last night" in text:
        found.append(today - timedelta(days=1))
    for at, name in enumerate("monday tuesday wednesday thursday friday saturday sunday".split()):
        if re.search(rf"\b(on|last)?\s*{name}\b", text):
            back = (today.weekday() - at) % 7 or 7
            found.append(today - timedelta(days=back))
    for match in re.finditer(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b", text):
        if match.group(1) == "may" and not re.match(r"may\s+\d", match.group(0)):
            continue
        try:
            day = today.replace(month=MONTHS[match.group(1)], day=int(match.group(2)))
        except ValueError:
            continue
        found.append(day if day <= today else day.replace(year=day.year - 1))
    if not found:
        for match in re.finditer(r"\b(?:on\s+)?(?:the\s+)(\d{1,2})(?:st|nd|rd|th)\b|\bon\s+(\d{1,2})(?:st|nd|rd|th)\b", text):
            number = int(match.group(1) or match.group(2))
            month, year = today.month, today.year
            for _ in range(12):  # the most recent month that has that day
                try:
                    day = today.replace(year=year, month=month, day=number)
                    if day <= today:
                        found.append(day)
                        break
                except ValueError:
                    pass
                month, year = (12, year - 1) if month == 1 else (month - 1, year)
    return found


class NoteStore:
    """One folder per note: its details, and its lines added one at a time so nothing's rewritten or lost in a crash."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _folder(self, note_id: str) -> Path:
        if not NOTE_ID.fullmatch(str(note_id)):
            raise KeyError(note_id)
        return self.root / note_id

    def meta(self, note_id: str) -> dict:
        try:
            return json.loads((self._folder(note_id) / "note.json").read_text("utf-8"))
        except (OSError, ValueError) as e:
            raise KeyError(note_id) from e

    def _save(self, meta: dict) -> None:
        folder = self._folder(meta["id"])
        folder.mkdir(parents=True, exist_ok=True)
        part = folder / "note.tmp"
        part.write_text(json.dumps(meta), "utf-8")
        part.replace(folder / "note.json")

    def create(self, name: str = "") -> dict:
        now = time.time()
        mine = self.my_name()
        meta = {"id": uuid.uuid4().hex[:12], "name": str(name).strip()[:80] or f"Notes {nice_time(now)}", "created": now, "updated": now, "names": {"you": mine} if mine else {}, "named_by_hand": [], "voices": []}
        self._save(meta)
        return meta

    def listing(self) -> list[dict]:
        found = []
        if self.root.exists():
            for folder in self.root.iterdir():
                if not folder.is_dir():
                    continue
                try:
                    meta = self.meta(folder.name)
                except KeyError:
                    continue
                path = folder / "lines.jsonl"
                count = sum(1 for _ in path.open("rb")) if path.exists() else 0
                found.append({k: meta[k] for k in ("id", "name", "created", "updated")} | {"lines": count})
        return sorted(found, key=lambda n: -n["updated"])

    def latest(self) -> dict | None:
        found = self.listing()
        return found[0] if found else None

    def rename(self, note_id: str, name: str) -> None:
        meta = self.meta(note_id)
        meta["name"] = str(name).strip()[:80] or meta["name"]
        self._save(meta)

    def name_person(self, note_id: str, who: str, name: str) -> None:
        meta = self.meta(note_id)
        who = str(who)[:20]
        name = re.sub(r"\s+", " ", str(name)).strip()[:40]
        if name:
            meta["names"][who] = name
            meta.setdefault("named_by_hand", []).append(who)  # what you typed beats anything it heard
            if who == "you":
                self.set_my_name(name)
            else:
                number = who.removeprefix("person")
                self.remember_voice(name, next((v["print"] for v in meta.get("voices", []) if str(v.get("n")) == number and v.get("print")), None))
        else:
            meta["names"].pop(who, None)
        self._save(meta)

    def heard_name(self, note_id: str, who: str, name: str) -> None:
        """Someone said who they are. Every line of theirs in this note now shows it, the earlier ones too."""
        meta = self.meta(note_id)
        if who in meta.get("named_by_hand", []) or meta["names"].get(who) == name:
            return
        meta["names"][who] = name
        self._save(meta)
        if who == "you":
            self.set_my_name(name)

    # -- people it's been told the names of, to know them next time ------------------------------------
    def _voices_file(self) -> Path:
        return self.root / "known_voices.json"

    def known_voices(self) -> dict:
        try:
            return json.loads(self._voices_file().read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def remember_voice(self, name: str, voice: list | None) -> None:
        """Only for someone with a name. A description of how they sound, on this computer. Forget them all with one button."""
        if voice:
            known = self.known_voices()
            known[name] = voice
            self.root.mkdir(parents=True, exist_ok=True)
            self._voices_file().write_text(json.dumps(known), "utf-8")

    def voice_name(self, voice: list | None) -> str:
        if not voice:
            return ""
        best = max(self.known_voices().items(), key=lambda kv: similar(voice, kv[1]), default=None)
        return best[0] if best and similar(voice, best[1]) >= SAME_PERSON else ""

    def forget_voices(self) -> None:
        self._voices_file().unlink(missing_ok=True)

    def my_name(self) -> str:
        try:
            return json.loads((self.root / "me.json").read_text("utf-8")).get("name", "")
        except (OSError, ValueError):
            return ""

    def set_my_name(self, name: str) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "me.json").write_text(json.dumps({"name": name}), "utf-8")

    def delete(self, note_id: str) -> None:
        folder = self._folder(note_id)
        if not folder.exists():
            raise KeyError(note_id)
        shutil.rmtree(folder)

    def add_line(self, note_id: str, at: float, who: str, text: str, source: str, voices: list | None = None) -> None:
        meta = self.meta(note_id)
        with (self._folder(note_id) / "lines.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps({"t": at, "who": who, "text": text, "from": source}, ensure_ascii=False) + "\n")
        meta["updated"] = time.time()
        if voices is not None:
            meta["voices"] = voices
        self._save(meta)

    def relabel(self, note_id: str, mapping: dict[int, int], voices: list) -> None:
        """After a conversation: lines from people who turned out to be the same person are put together."""
        if all(old == new for old, new in mapping.items()):
            return
        change = {f"person{old}": f"person{new}" for old, new in mapping.items()}
        path = self._folder(note_id) / "lines.jsonl"
        lines = self.lines(note_id)
        for line in lines:
            line["who"] = change.get(line["who"], line["who"])
        tmp = path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), "utf-8")
        tmp.replace(path)
        meta = self.meta(note_id)
        names = {}
        for who, name in meta["names"].items():
            names.setdefault(change.get(who, who), name)
        meta["names"], meta["voices"] = names, voices
        meta["named_by_hand"] = sorted({change.get(w, w) for w in meta.get("named_by_hand", [])})
        self._save(meta)

    def lines(self, note_id: str) -> list[dict]:
        path = self._folder(note_id) / "lines.jsonl"
        if not path.exists():
            return []
        found = []
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                try:
                    found.append(json.loads(line))
                except ValueError:
                    pass
        return found

    def view(self, note_id: str) -> dict:
        meta, lines = self.meta(note_id), self.lines(note_id)
        return {k: meta[k] for k in ("id", "name", "created", "updated")} | {"people": self._people(lines, meta), "lines": [self._shown(line, meta) | {"t": line["t"]} for line in lines[-2000:]]}

    @staticmethod
    def _people(lines: list[dict], meta: dict) -> list[dict]:
        others = sorted({l["who"] for l in lines if l["who"] != "you"})
        return [{"who": w, "label": label_of(w, meta["names"], len(others))} for w in (["you"] if any(l["who"] == "you" for l in lines) else []) + others]

    @staticmethod
    def _shown(line: dict, meta: dict, others: int | None = None) -> dict:
        return {"who": line["who"], "label": label_of(line["who"], meta["names"], others if others is not None else len(meta.get("voices") or [1])), "text": line["text"], "when": nice_time(line["t"])}

    def find(self, question: str, note_id: str | None = None, today: datetime | None = None) -> dict:
        """The lines that answer a question. A day on its own brings back everything said that day, and words narrow it down."""
        days = set(dates_in(question, today))
        words = {w for w in re.findall(r"[a-z0-9']+", re.sub(r"\b(jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|\b\d{1,2}(st|nd|rd|th)\b|\b(today|yesterday|morning|night|last|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", " ", question.lower())) if w not in STOP_WORDS and len(w) > 1}
        notes = [note_id] if note_id else [n["id"] for n in self.listing()]
        named_people = {}
        rows = []
        for nid in notes:
            try:
                meta = self.meta(nid)
            except KeyError:
                continue
            lines = self.lines(nid)
            others = len({l["who"] for l in lines if l["who"] != "you"})
            for name_key, name in meta["names"].items():
                if re.search(rf"\b{re.escape(name.lower())}\b", question.lower()):
                    named_people[nid] = name_key
                    words -= set(re.findall(r"[a-z0-9']+", name.lower()))
            for at, line in enumerate(lines):
                rows.append((nid, meta, lines, at, line, others))
        who_wanted = "you" if ME_ASKED.search(question) else "others" if OTHERS_ASKED.search(question) else None
        def allowed(nid: str, line: dict) -> bool:
            if nid in named_people:
                return line["who"] == named_people[nid]
            return who_wanted is None or (line["who"] == "you") == (who_wanted == "you")
        day_rows = [r for r in rows if not days or datetime.fromtimestamp(r[4]["t"]).date() in days]
        chosen: list[tuple] = []
        if words:
            scored = []
            for row in day_rows:
                text = row[4]["text"].lower()
                score = sum(1 for w in words if re.search(rf"\b{re.escape(w)}", text))
                if score and allowed(row[0], row[4]):
                    scored.append((score, row))
            scored.sort(key=lambda s: (-s[0], s[1][4]["t"]))
            for _, (nid, meta, lines, at, _line, others) in scored[:12]:  # with what was said either side, since a line alone can mislead
                for near in range(max(0, at - 2), min(len(lines), at + 3)):
                    if abs(lines[near]["t"] - lines[at]["t"]) < NEAR_SECONDS:
                        chosen.append((nid, meta, lines[near], others))
        if not chosen and days:
            chosen = [(r[0], r[1], r[4], r[5]) for r in day_rows if allowed(r[0], r[4])] or [(r[0], r[1], r[4], r[5]) for r in day_rows]
        elif not chosen and not words:  # "what did my friend say?": no day and nothing specific, so the most recent
            recent = sorted((r for r in rows if allowed(r[0], r[4])), key=lambda r: r[4]["t"])[-RECENT_LINES:]
            chosen = [(r[0], r[1], r[4], r[5]) for r in recent]
        seen, ordered = set(), []
        for nid, meta, line, others in sorted(chosen, key=lambda c: c[2]["t"]):
            key = (nid, line["t"], line["text"])
            if key not in seen:
                seen.add(key)
                ordered.append({"note": meta["name"], "note_id": nid} | self._shown(line, meta, others))
        return {"lines": ordered[:MAX_LINES_RETURNED], "more": max(0, len(ordered) - MAX_LINES_RETURNED), "days": [d.isoformat() for d in sorted(days)]}


class Phrases:
    """Cuts a stream of sound into what was said between pauses, following how loud the room is."""

    def __init__(self, floor: float = 0.005, lowest: float = 0.008, pause: float = PAUSE_SECONDS) -> None:
        self.floor, self.lowest, self.pause = floor, lowest, pause
        self.before: list[np.ndarray] = []
        self.phrase: list[np.ndarray] | None = None
        self.loud = 0
        self.quiet = self.voiced = self.total = 0.0
        self.started = 0.0

    def feed(self, block: np.ndarray, now: float) -> tuple[float, np.ndarray] | None:
        seconds = block.size / RATE
        rms = float(np.sqrt(np.mean(block ** 2))) if block.size else 0.0
        if self.phrase is None:
            self.floor = self.floor * 0.98 + min(rms, self.floor * 3 + 0.002) * 0.02
        voice = rms > max(self.lowest, self.floor * 2.8)
        if self.phrase is None:
            self.before.append(block)
            while sum(b.size for b in self.before) > RATE * BEFORE_SECONDS:
                self.before.pop(0)
            self.loud = self.loud + 1 if voice else 0
            if self.loud >= 2:
                self.phrase, self.before = list(self.before), []
                self.quiet, self.voiced, self.total = 0.0, self.loud * seconds, sum(b.size for b in self.phrase) / RATE
                self.started = now - self.total
            return None
        self.phrase.append(block)
        self.total += seconds
        if voice:
            self.quiet, self.voiced = 0.0, self.voiced + seconds
        else:
            self.quiet += seconds
        if self.quiet >= self.pause or self.total >= LONGEST_PHRASE:
            return self.flush()
        return None

    def flush(self) -> tuple[float, np.ndarray] | None:
        if self.phrase is None:
            return None
        parts, spoke, started = self.phrase, self.voiced, self.started
        self.phrase, self.loud = None, 0
        return (started, np.concatenate(parts)) if spoke >= SHORTEST_SPEECH else None


class NoteTaker:
    def __init__(self, store: NoteStore, hearing, say: Callable[[str, str], None] | None = None) -> None:
        self.store = store
        self.hearing = hearing
        self.say = say
        self.note_id: str | None = None
        self.problem = ""
        self.heard: dict[str, bool] = {}
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._queue: queue.Queue = queue.Queue(maxsize=400)
        self._people: People | None = None
        self._speakers_said: list[tuple[float, str]] = []
        self._recent = ""
        self.cleaning = True

    @property
    def running(self) -> bool:
        return self.note_id is not None

    def start(self, note_id: str | None = None) -> dict:
        if self.running:
            raise ValueError("Notes are already being taken.")
        if not speech.available():
            raise ValueError("Voice Notes needs speech-to-text, which isn't installed.")
        meta = self.store.meta(note_id) if note_id else self.store.create()
        self.note_id, self.problem, self.heard = meta["id"], "", {}
        self._people = People(meta.get("voices") or [])
        self._speakers_said = []
        self._recent = ""
        self._stop.clear()
        self._threads = [threading.Thread(target=t, daemon=True) for t in (self._listen_mic, self._listen_speakers, self._work)]
        for thread in self._threads:
            thread.start()
        return meta

    def stop(self) -> None:
        if not self.running:
            return
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=30)
        try:
            if self._people:
                self.store.relabel(self.note_id, self._people.merge(), self._people.known)
        except (OSError, ValueError, KeyError):
            pass
        self._threads, self.note_id = [], None

    def _listen_mic(self) -> None:
        try:
            import sounddevice
            cutter = Phrases()
            with sounddevice.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=RATE // 10) as stream:
                while not self._stop.is_set():
                    block, _ = stream.read(RATE // 10)
                    self._heard_from("mic", cutter.feed(block[:, 0].copy(), time.time()))
                self._heard_from("mic", cutter.flush())
        except Exception as e:
            self.problem = f"The microphone isn't working: {str(e)[:150]}"

    def _listen_speakers(self) -> None:
        """What's playing on this computer, like a call in any app. It's silent when nothing plays, so this waits on a callback."""
        try:
            import pyaudiowpatch as pa
        except ImportError:
            self.problem = self.problem or "Other people on calls can't be heard: a part of this isn't installed."
            return
        audio, stream = None, None
        try:
            audio = pa.PyAudio()
            device = audio.get_default_wasapi_loopback()
            rate, channels = int(device["defaultSampleRate"]), int(device["maxInputChannels"])
            blocks: queue.Queue = queue.Queue(maxsize=600)

            def arrived(data, frames, info, status):
                try:
                    blocks.put_nowait(data)
                except queue.Full:
                    pass
                return (None, pa.paContinue)
            stream = audio.open(format=pa.paFloat32, channels=channels, rate=rate, input=True, input_device_index=device["index"], frames_per_buffer=rate // 10, stream_callback=arrived)
            cutter = Phrases(floor=0.001, lowest=0.003)
            while not self._stop.is_set():
                try:
                    raw = blocks.get(timeout=0.2)
                except queue.Empty:
                    if (found := cutter.feed(np.zeros(RATE // 5, dtype=np.float32), time.time())):  # nothing arriving is silence
                        self._heard_from("speakers", found)
                    continue
                samples = np.frombuffer(raw, dtype=np.float32).reshape(-1, channels).mean(axis=1)
                if rate != RATE:
                    size = max(1, round(samples.size * RATE / rate))
                    samples = np.interp(np.linspace(0, samples.size, size, endpoint=False), np.arange(samples.size), samples).astype(np.float32)
                self._heard_from("speakers", cutter.feed(samples, time.time()))
            self._heard_from("speakers", cutter.flush())
        except Exception as e:
            self.problem = self.problem or f"Other people on calls can't be heard: {str(e)[:150]}"
        finally:
            try:
                if stream:
                    stream.stop_stream()
                    stream.close()
                if audio:
                    audio.terminate()
            except Exception:
                pass

    def _heard_from(self, source: str, found) -> None:
        if not found:
            return
        self.heard[source] = True
        try:
            self._queue.put_nowait((source, *found))
        except queue.Full:
            self.problem = "It's falling behind, so a little was missed."

    def _work(self) -> None:
        while not self._stop.is_set() or not self._queue.empty():
            try:
                source, at, samples = self._queue.get(timeout=0.3)
            except queue.Empty:
                continue
            try:
                self.write_down(source, at, samples)
            except Exception as e:
                self.problem = f"Couldn't write something down: {str(e)[:150]}"

    def write_down(self, source: str, at: float, samples: np.ndarray) -> None:
        note_id = self.note_id
        if not note_id:
            return
        if source == "mic" and self.cleaning:
            samples = self.hearing.clean(samples)
        names = " ".join(dict.fromkeys([*self.store.meta(note_id)["names"].values(), *self.store.known_voices().keys()]))
        # What was just said, and the names in this note, help it spell names and companies the same way each time.
        for start, end, text in speech.transcribe_parts(samples, hint=f"{names}. {self._recent}".strip(". "), careful=True):
            piece = samples[int(start * RATE):int(end * RATE)]
            when = at + start
            if source == "speakers":
                self._speakers_said = [(t, s) for t, s in self._speakers_said if when - t < ECHO_SECONDS] + [(when, text)]
            elif self._is_echo(when, text):
                continue  # the microphone picking up the speakers: already written down as them
            voice = self.hearing.print_of(piece) if piece.size else None
            seconds = piece.size / RATE
            if source == "mic":
                me = None if not self.hearing.mine or voice is None else self.hearing.is_me(piece)
                who = "you" if me is not False else f"person{self._people.who(voice, seconds)}"
            else:
                who = f"person{self._people.who(voice, seconds)}"
            self._recent = (self._recent + " " + text)[-300:]
            self.store.add_line(note_id, when, who, text, source, self._people.known)
            if name := name_in(text):
                self.store.heard_name(note_id, who, name)
                if who != "you":
                    self.store.remember_voice(name, voice)
            elif who != "you" and who not in self.store.meta(note_id)["names"] and (known := self.store.voice_name(voice)):
                self.store.heard_name(note_id, who, known)  # someone it already knows from another note

    def _is_echo(self, when: float, text: str) -> bool:
        return any(abs(when - t) < ECHO_SECONDS and difflib.SequenceMatcher(None, text.lower(), said.lower()).ratio() > 0.6 for t, said in self._speakers_said)
