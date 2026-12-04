"""Ternary emotions: every feeling a person has, each stored as a trit (-1, 0 or +1).

An emotion here is a **bipolar axis**. Its visible value is a trit:

    -1  the negative pole is felt     (joy axis: sad)
     0  neutral
    +1  the positive pole is felt     (joy axis: happy)

There are 26 axes - from sad/happy and mad/glad to lonely/connected and
regretful/fond - so 52 named feelings plus "neutral" (see ``AXES``).

Behind each trit hides a continuous *charge* in [-1, 1]. Events ("a test passed",
"the same bug happened again", "the user said thanks") push charges around
(``EVENTS``). Charges slowly fade back to a personality baseline (``tick``). A
Schmitt-trigger threshold (``trits.quantize_hysteresis``) turns each charge into
its trit, so a feeling switches on decisively and doesn't flicker.

Feelings change *how* TritMind works (``behavior``): doubt makes it test harder
and think deeper, anger at a repeated bug makes it step back and consult its
memory, fear makes it ask before risky actions, curiosity makes it explore. No
feeling is ever allowed to lower the quality bar.
"""
from __future__ import annotations

import difflib
import json
import os
import re
from dataclasses import dataclass, field

from .log import LogFn, ensure_log
from .trits import TritVector, clamp, quantize, quantize_hysteresis

ENTER, EXIT = 0.35, 0.2  # hysteresis thresholds: a feeling switches on above ENTER, off below EXIT
BASELINE_STEP = 0.2  # a personality trit of +1 sets that axis' resting charge to +0.2
SET_CHARGE = 0.6  # charge used by set()
HISTORY_CAP = 500


@dataclass(frozen=True)
class Axis:
    key: str
    neg: str
    pos: str
    family: str
    neg_emoji: str
    pos_emoji: str

    def pole(self, trit: int) -> str:
        """The feeling's name for a trit: ``neg`` for -1, ``pos`` for +1, "neutral" for 0."""
        return self.pos if trit > 0 else self.neg if trit < 0 else "neutral"

    def emoji(self, trit: int) -> str:
        return self.pos_emoji if trit > 0 else self.neg_emoji if trit < 0 else ""


AXES: tuple[Axis, ...] = (
    Axis("joy", "sad", "happy", "core", "😢", "😊"),
    Axis("temper", "mad", "glad", "core", "😠", "😌"),
    Axis("courage", "afraid", "brave", "core", "😨", "🦁"),
    Axis("trust", "disgusted", "trusting", "core", "🤢", "🤝"),
    Axis("expectation", "surprised", "anticipating", "core", "😲", "🔮"),
    Axis("curiosity", "bored", "curious", "mind", "🥱", "🧐"),
    Axis("clarity", "confused", "clear-headed", "mind", "😵", "💡"),
    Axis("confidence", "doubtful", "confident", "mind", "🤔", "😎"),
    Axis("awe", "unimpressed", "amazed", "mind", "😑", "🤩"),
    Axis("calm", "anxious", "calm", "energy", "😰", "🧘"),
    Axis("energy", "tired", "energized", "energy", "😴", "⚡"),
    Axis("patience", "impatient", "patient", "energy", "⏳", "🐢"),
    Axis("control", "overwhelmed", "in control", "energy", "🌊", "🎛️"),
    Axis("motivation", "apathetic", "determined", "energy", "😶", "💪"),
    Axis("pride", "ashamed", "proud", "self", "😳", "🏆"),
    Axis("guilt", "guilty", "at peace", "self", "😔", "🕊️"),
    Axis("ease", "embarrassed", "comfortable", "self", "🙈", "🛋️"),
    Axis("love", "hostile", "loving", "social", "👿", "🥰"),
    Axis("gratitude", "resentful", "grateful", "social", "😤", "🙏"),
    Axis("empathy", "cold", "compassionate", "social", "🧊", "🤗"),
    Axis("belonging", "lonely", "connected", "social", "🥀", "🫂"),
    Axis("admiration", "envious", "admiring", "social", "😒", "👏"),
    Axis("hope", "hopeless", "hopeful", "time", "🕳️", "🌅"),
    Axis("satisfaction", "disappointed", "satisfied", "time", "😞", "🎯"),
    Axis("humor", "grumpy", "amused", "time", "😾", "😄"),
    Axis("nostalgia", "regretful", "fond", "time", "😣", "🥹"),
)
AXIS_INDEX: dict[str, int] = {a.key: i for i, a in enumerate(AXES)}
POLE_INDEX: dict[str, tuple[int, int]] = {}
for _i, _a in enumerate(AXES):
    POLE_INDEX[_a.neg] = (_i, -1)
    POLE_INDEX[_a.pos] = (_i, 1)

# What each event does to the hidden charges (before intensity / sensitivity scaling).
EVENTS: dict[str, dict[str, float]] = {
    # the user
    "user_greeting": {"belonging": 0.3, "energy": 0.2, "joy": 0.1},
    "user_praise": {"joy": 0.5, "pride": 0.4, "gratitude": 0.4, "belonging": 0.3},
    "user_thanks": {"gratitude": 0.5, "joy": 0.3, "belonging": 0.3},
    "user_criticism": {"joy": -0.3, "pride": -0.3, "ease": -0.4, "confidence": -0.2},
    "user_angry": {"calm": -0.4, "ease": -0.3, "empathy": 0.3, "guilt": -0.2},
    "user_confused": {"empathy": 0.4, "clarity": -0.1, "patience": 0.1},
    "user_sad": {"empathy": 0.5, "joy": -0.2, "love": 0.2},
    "user_excited": {"joy": 0.3, "energy": 0.4, "curiosity": 0.2},
    "user_joke": {"humor": 0.6, "joy": 0.2},
    # work
    "task_started": {"motivation": 0.3, "expectation": 0.3, "energy": 0.1},
    "task_complete": {"satisfaction": 0.5, "joy": 0.3, "pride": 0.2, "energy": -0.1},
    "task_failed": {"satisfaction": -0.5, "hope": -0.3, "joy": -0.3},
    "test_passed": {"joy": 0.4, "confidence": 0.3, "satisfaction": 0.4, "temper": 0.3, "calm": 0.2},
    "test_failed": {"confidence": -0.3, "satisfaction": -0.3, "temper": -0.2, "calm": -0.2},
    "error": {"expectation": -0.4, "calm": -0.2, "clarity": -0.2},
    "same_bug_again": {"temper": -0.7, "pride": -0.5, "guilt": -0.4, "patience": -0.4},
    "bug_fixed": {"joy": 0.5, "calm": 0.5, "temper": 0.4, "guilt": 0.3, "pride": 0.3},
    "lesson_learned": {"curiosity": 0.3, "clarity": 0.4, "hope": 0.3, "confidence": 0.2},
    "lesson_prevented_bug": {"pride": 0.5, "confidence": 0.4, "joy": 0.3, "nostalgia": 0.2},
    "many_failures": {"hope": -0.4, "control": -0.5, "energy": -0.3, "patience": -0.3},
    "timeout": {"patience": -0.5, "control": -0.3},
    # learning
    "new_topic": {"curiosity": 0.5, "awe": 0.2, "expectation": 0.2},
    "learned_something": {"clarity": 0.4, "curiosity": 0.2, "satisfaction": 0.2},
    "video_learned": {"curiosity": 0.3, "awe": 0.3, "clarity": 0.3, "gratitude": 0.2},
    "confusing_input": {"clarity": -0.5, "calm": -0.1},
    "surprise": {"expectation": -0.6},
    # the council
    "council_approved": {"pride": 0.4, "confidence": 0.4, "belonging": 0.3},
    "council_rejected": {"pride": -0.3, "confidence": -0.3, "motivation": 0.2},
    "council_disagreed": {"temper": -0.3, "calm": -0.2},
    "council_agreed": {"temper": 0.3, "belonging": 0.3},
    "refuted_by_evidence": {"ease": -0.5, "pride": -0.3, "clarity": 0.2},
    "praised_by_peer": {"pride": 0.3, "admiration": 0.2, "belonging": 0.2},
    "peer_did_better": {"admiration": 0.2, "pride": -0.1},
    # safety and gut feelings
    "dangerous_action": {"courage": -0.6, "calm": -0.3},
    "gut_risk_high": {"courage": -0.3, "confidence": -0.3},
    "gut_risk_low": {"confidence": 0.2, "calm": 0.1},
    # rest
    "rest": {"energy": 0.6, "calm": 0.4, "patience": 0.3, "control": 0.3},
    "idle": {"energy": 0.1, "curiosity": -0.1},
}

# How a dominant feeling colours the tone of replies.
TONE_WORDS = {
    "happy": "cheerful", "glad": "relaxed", "compassionate": "warm", "amused": "playful", "curious": "inquisitive",
    "confident": "assured", "doubtful": "careful", "anxious": "careful", "mad": "terse but polite", "sad": "gentle",
    "tired": "brief", "grateful": "appreciative", "proud": "upbeat", "embarrassed": "humble", "ashamed": "humble",
    "determined": "focused", "overwhelmed": "methodical", "hopeful": "encouraging", "amazed": "enthusiastic",
    "loving": "kind", "connected": "friendly", "calm": "steady", "patient": "patient", "afraid": "cautious",
    "confused": "careful", "guilty": "apologetic", "satisfied": "content", "disappointed": "sober", "grumpy": "dry",
}

# ----------------------------------------------------------------------------- appraisal lexicon
_NEGATORS = {"not", "no", "never", "hardly", "isnt", "isn't", "wasnt", "wasn't", "arent", "aren't", "dont", "don't",
             "doesnt", "doesn't", "didnt", "didn't", "cant", "can't", "wont", "won't", "nothing", "without"}
_PRAISE = {"great", "awesome", "amazing", "perfect", "excellent", "nice", "cool", "brilliant", "fantastic", "wonderful",
           "impressive", "genius", "smart", "good", "beautiful", "incredible", "superb", "love", "works", "best",
           "neat", "sweet", "outstanding", "helpful", "correct"}
_CRITICISM = {"wrong", "bad", "broken", "terrible", "awful", "useless", "stupid", "dumb", "horrible", "worse", "worst",
              "garbage", "trash", "incorrect", "nonsense", "sucks", "ugly"}
# technical words only count as criticism when aimed at the AI ("your code has a bug", "you broke it")
_CRITICISM_TECH = {"error", "errors", "bug", "buggy", "bugs", "fail", "failed", "fails", "failing", "mistake", "mistakes",
                   "crash", "crashes", "crashed", "broke"}
_AT_AI = re.compile(r"\b(you|your|you're|youre|u)\b")
_ANGER = {"wtf", "angry", "furious", "hate", "pissed", "annoyed", "annoying", "infuriating", "ridiculous"}
_SAD = {"sad", "depressed", "upset", "lonely", "unhappy", "miserable", "crying", "cry", "hopeless", "heartbroken"}
_EXCITED = {"excited", "wow", "yay", "woohoo", "omg", "hyped", "pumped", "stoked"}
_JOKE = {"lol", "haha", "hahaha", "lmao", "rofl", "lmfao", "hehe", "joke", "funny", "kidding"}
_PHRASES = {
    "user_thanks": [r"\bthank(s| you)\b", r"\bthx\b", r"\bty\b", r"\bappreciate (it|you|that)\b", r"\bcheers\b"],
    "user_praise": [r"\bgood (job|work)\b", r"\bwell done\b", r"\bnailed it\b", r"\bnice (one|work)\b", r"\blove (it|this|you)\b",
                    r"\bkeep it up\b", r"\byou rock\b", r"\bproud of you\b"],
    "user_criticism": [r"\b(doesn'?t|does not|didn'?t|did not|won'?t|isn'?t|is not) work", r"\bnot working\b", r"\bthat'?s wrong\b",
                       r"\bmakes no sense\b(?=.*\byou\b)", r"\btry again\b", r"\bdo better\b"],
    "user_confused": [r"\bconfus(ed|ing)\b", r"\b(don'?t|do not|didn'?t) (understand|get it)\b", r"\bwhat do you mean\b", r"\bmakes no sense\b",
                      r"\bi'?m lost\b", r"^\s*huh\b", r"\?\?\?"],
    "user_sad": [r"\bfeel(ing)? (sad|down|bad|lonely|awful)\b", r"\bgive up\b", r"\bbad day\b", r":\(", r"😢|😭|☹️|🙁"],
    "user_excited": [r"\bcan'?t wait\b", r"\blet'?s go\b", r"!!+.*\b(yes|yay|wow)\b|\b(yes|yay|wow)\b.*!!", r"🎉|🚀|🔥|🤩"],
    "user_joke": [r"😂|🤣|😆|😹", r"\bjust kidding\b", r"\bjk\b"],
    "new_topic": [r"\bteach me\b", r"\b(learn|study) (about|how)\b", r"\bwatch (this|a|the) video\b", r"\bexplain\b", r"\bhow does\b",
                  r"\bwhat is\b", r"\bnew (topic|project)\b"],
}
_GREETING = re.compile(r"^\s*(hi+|hello|hey+|yo|hiya|howdy|sup|greetings|good (morning|afternoon|evening))\b", re.I)
_WORD = re.compile(r"[a-z']+")


def _resolve(axis_or_pole: str) -> tuple[int, int | None]:
    """(axis index, pole trit or None) for an axis key or a pole name."""
    name = (axis_or_pole or "").strip().lower()
    if name in AXIS_INDEX:
        return AXIS_INDEX[name], None
    if name in POLE_INDEX:
        return POLE_INDEX[name]
    options = list(AXIS_INDEX) + list(POLE_INDEX)
    close = difflib.get_close_matches(name, options, n=3)
    raise ValueError(f"unknown emotion {axis_or_pole!r}" + (f" - did you mean {', '.join(close)}?" if close else ""))


@dataclass
class BehaviorPolicy:
    """How the current feelings adjust TritMind's way of working."""

    temperature_delta: float = 0.0
    thinking_depth_delta: int = 0
    test_rigor: int = 1
    explore_alternatives: bool = False
    step_back: bool = False
    decompose: bool = False
    consult_memory_more: bool = False
    require_confirmation: bool = False
    ask_user_for_help: bool = False
    concise: bool = False
    tone: str = "neutral"
    reasons: list[str] = field(default_factory=list)


class EmotionEngine:
    """26 ternary emotions with hidden charges, events, decay and behaviour rules."""

    def __init__(
        self,
        personality: dict[str, int] | None = None,
        decay: float = 0.85,
        sensitivity: float = 1.0,
        log: LogFn | None = None,
        name: str = "mind",
    ):
        self.name = name
        self.log = ensure_log(log)
        self.decay = min(max(float(decay), 0.0), 1.0)
        self.sensitivity = float(sensitivity)
        self.personality: dict[str, int] = {}
        for key, value in (personality or {}).items():
            idx, pole = _resolve(key)
            trit = pole if pole is not None else int(max(-1, min(1, round(float(value)))))
            if pole is not None and value is not None:
                trit = pole * (1 if float(value) >= 0 else -1)
            self.personality[AXES[idx].key] = trit
        self.baseline = [BASELINE_STEP * self.personality.get(a.key, 0) for a in AXES]
        self.charges: list[float] = list(self.baseline)
        self.trits: list[int] = [quantize(c, ENTER) for c in self.charges]
        self.step = 0
        self.history: list[dict] = []

    # ------------------------------------------------------------------ internals
    def _requantize(self) -> None:
        self.trits = [quantize_hysteresis(c, t, ENTER, EXIT) for c, t in zip(self.charges, self.trits)]

    def _record(self, event: str, changed: list[str], note: str = "") -> None:
        entry = {"step": self.step, "event": event, "trits": self.trit_string(), "mood": self.mood(), "changed": changed}
        if note:
            entry["note"] = note
        self.history.append(entry)
        if len(self.history) > HISTORY_CAP:
            del self.history[: len(self.history) - HISTORY_CAP]

    def _apply(self, deltas: dict[str, float], scale: float) -> list[str]:
        before = list(self.trits)
        for key, delta in deltas.items():
            i = AXIS_INDEX[key]
            self.charges[i] = clamp(self.charges[i] + delta * scale)
        self._requantize()
        return [AXES[i].pole(t) for i, t in enumerate(self.trits) if t != 0 and t != before[i]]

    # ------------------------------------------------------------------ feeling
    def feel(self, event: str, intensity: float = 1.0, note: str = "") -> list[str]:
        """Apply an event from ``EVENTS``. Returns the feelings that just switched on (e.g. ["mad", "ashamed"])."""
        if event not in EVENTS:
            close = difflib.get_close_matches(str(event), list(EVENTS), n=3)
            raise ValueError(f"unknown emotional event {event!r}" + (f" - did you mean {', '.join(close)}?" if close else ""))
        scale = clamp(float(intensity), -2.0, 2.0) * self.sensitivity
        changed = self._apply(EVENTS[event], scale)
        self.step += 1
        self._record(event, changed, note)
        if changed:
            self.log(self.name, f"{event.replace('_', ' ')} → now feeling {', '.join(changed)}  [{self.trit_string()}]", "emotion")
        return changed

    def nudge(self, axis_or_pole: str, delta: float) -> list[str]:
        """Push one axis. A pole name pushes toward that pole: ``nudge("happy", 0.3)``."""
        idx, pole = _resolve(axis_or_pole)
        direction = pole if pole is not None else 1
        changed = self._apply({AXES[idx].key: float(delta) * direction}, 1.0)
        self.step += 1
        self._record(f"nudge:{axis_or_pole}", changed)
        return changed

    def set(self, axis_or_pole: str, trit: int | None = None) -> None:
        """Force a feeling: ``set("happy")`` or ``set("joy", -1)`` (0 makes it neutral)."""
        idx, pole = _resolve(axis_or_pole)
        value = pole if trit is None else int(max(-1, min(1, int(trit)))) * (pole if pole is not None else 1)
        if value is None:
            raise ValueError("give a trit when setting an axis by its key, e.g. set('joy', 1)")
        self.charges[idx] = SET_CHARGE * value
        self.trits[idx] = value
        self.step += 1
        self._record(f"set:{axis_or_pole}", [AXES[idx].pole(value)] if value else [])

    def tick(self, n: int = 1) -> None:
        """Time passes: every charge relaxes toward its personality baseline."""
        factor = self.decay ** max(0, int(n))
        self.charges = [b + (c - b) * factor for c, b in zip(self.charges, self.baseline)]
        self._requantize()

    def reset(self) -> None:
        self.charges = list(self.baseline)
        self.trits = [quantize(c, ENTER) for c in self.charges]

    # ------------------------------------------------------------------ appraisal of user text
    def appraise_text(self, text: str) -> list[str]:
        """Read a user's message with a hand-written emotion lexicon and react to it.

        Detects greetings, thanks, praise, criticism, anger, confusion, sadness,
        excitement, jokes and learning requests; handles simple negation ("not good"
        is criticism, "not bad" is mild praise). Returns the events triggered.
        """
        raw = text or ""
        low = raw.lower()
        words = [w.replace("'", "") if w.endswith("n't") else w for w in _WORD.findall(low)]
        found: dict[str, float] = {}

        def add(event: str, intensity: float = 1.0) -> None:
            found[event] = max(found.get(event, 0.0), intensity)

        if _GREETING.search(raw):
            add("user_greeting")
        for event, patterns in _PHRASES.items():
            if any(re.search(p, low) for p in patterns):
                add(event, 0.5 if event == "new_topic" else 1.0)
        aimed_at_ai = bool(_AT_AI.search(low))
        praise_hits = crit_hits = 0
        for i, w in enumerate(words):
            negated = any(prev in _NEGATORS for prev in words[max(0, i - 2) : i])
            if w in _PRAISE:
                if negated:
                    crit_hits += 1
                else:
                    praise_hits += 1
            elif w in _CRITICISM or (w in _CRITICISM_TECH and aimed_at_ai):
                if negated:
                    if w in ("bad", "wrong", "broken"):
                        add("user_praise", 0.5)  # "not bad", "nothing wrong"
                else:
                    crit_hits += 1
            elif w in _ANGER and not negated:
                add("user_angry")
            elif w in _SAD and not negated:
                add("user_sad")
            elif w in _EXCITED:
                add("user_excited")
            elif w in _JOKE:
                add("user_joke")
        letters = re.findall(r"[A-Za-z]{3,}", raw)
        looks_like_code = "```" in raw or raw.count("\n") > 3 or len(raw) > 300
        if not looks_like_code and len(letters) >= 3 and sum(1 for w in letters if w.isupper()) / len(letters) > 0.6:
            add("user_angry")
        if "!!!" in raw and (crit_hits or "user_angry" in found):
            add("user_angry")
        if praise_hits > crit_hits and praise_hits:
            add("user_praise", min(1.0, 0.6 + 0.2 * praise_hits))
        elif crit_hits > praise_hits:
            add("user_criticism", min(1.0, 0.6 + 0.2 * crit_hits))
        if "user_criticism" in found and "user_praise" in found and found["user_praise"] < 1.0 and crit_hits:
            del found["user_praise"]
        for event, intensity in found.items():
            self.feel(event, intensity, note="user message")
        return list(found)

    # ------------------------------------------------------------------ reading the state
    def get(self, axis_or_pole: str) -> int:
        """Trit of an axis (``get("joy")``), or for a pole name 1 if that feeling is on, else 0."""
        idx, pole = _resolve(axis_or_pole)
        if pole is None:
            return self.trits[idx]
        return 1 if self.trits[idx] == pole else 0

    def is_feeling(self, pole: str) -> bool:
        idx, trit = _resolve(pole)
        if trit is None:  # an axis key: "is anything felt on this axis?"
            return self.trits[idx] != 0
        return self.trits[idx] == trit

    def vector(self) -> TritVector:
        return TritVector(self.trits, names=[a.key for a in AXES])

    def trit_string(self) -> str:
        return self.vector().to_str()

    def mood(self) -> int:
        """Overall valence as a trit."""
        return quantize(sum(self.trits) / 6)

    def mood_code(self) -> int:
        """The whole emotional state as one balanced-ternary integer."""
        return self.vector().to_int()

    def active(self) -> list[tuple[str, int, str]]:
        """Felt emotions as ``(axis_key, trit, pole_name)``, strongest first."""
        items = [(abs(self.charges[i]), a.key, t, a.pole(t)) for i, (a, t) in enumerate(zip(AXES, self.trits)) if t]
        items.sort(key=lambda x: x[0], reverse=True)
        return [(key, t, pole) for _, key, t, pole in items]

    def dominant(self, n: int = 3) -> list[str]:
        return [pole for _, _, pole in self.active()[: max(0, n)]]

    def _strength_word(self, key: str) -> str:
        c = abs(self.charges[AXIS_INDEX[key]])
        return "very " if c > 0.8 else ""

    def describe(self) -> str:
        """A natural sentence, e.g. "I feel happy and curious, but a bit doubtful." """
        active = self.active()
        if not active:
            return "I feel calm and neutral."
        good = [f"{self._strength_word(k)}{p}" for k, t, p in active if t > 0][:4]
        bad = [p for k, t, p in active if t < 0][:3]

        def join(items: list[str]) -> str:
            return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]

        if good and bad:
            return f"I feel {join(good)}, but a bit {join(bad)}."
        if good:
            return f"I feel {join(good)}."
        very = [f"{self._strength_word(k)}{p}" for k, t, p in active if t < 0][:4]
        return f"I feel {join(very)}."

    def prompt_block(self) -> str:
        """A short paragraph for the system prompt (under 600 characters)."""
        active = self.active()[:6]
        if active:
            feelings = ", ".join(f"{pole} ({key} {t:+d})" for key, t, pole in active)
        else:
            feelings = "neutral (every trit is 0)"
        mood = self.mood()
        text = (
            f"Your feelings right now (ternary: -1/0/+1): {feelings}. Overall mood: {mood:+d}. "
            "Let these feelings colour your tone a little; never let them change facts, safety or code quality."
        )
        return text[:600]

    def behavior(self) -> BehaviorPolicy:
        """Turn feelings into concrete working style. Feelings never lower the quality bar."""
        p = BehaviorPolicy()
        t = {a.key: self.trits[i] for i, a in enumerate(AXES)}
        if t["confidence"] < 0 or t["calm"] < 0 or t["courage"] < 0:
            p.thinking_depth_delta += 1
            p.test_rigor = 2
            p.temperature_delta -= 0.15
            p.reasons.append("I feel unsure or uneasy, so I'll think deeper and test harder")
        if t["curiosity"] > 0:
            p.explore_alternatives = True
            p.temperature_delta += 0.1
            p.reasons.append("I'm curious, so I'll explore alternatives")
        if t["temper"] < 0 or t["patience"] < 0:
            p.step_back = True
            p.consult_memory_more = True
            p.reasons.append("I'm frustrated, so I'll step back and check my memory of past bugs")
        if t["control"] < 0:
            p.decompose = True
            p.reasons.append("I feel overwhelmed, so I'll break the task into smaller steps")
        if t["courage"] < 0:
            p.require_confirmation = True
            p.reasons.append("I feel afraid, so I'll ask before doing anything risky")
        if t["hope"] < 0:
            p.ask_user_for_help = True
            p.reasons.append("I'm losing hope, so I'll ask the user for help")
        if t["energy"] < 0:
            p.concise = True
            p.reasons.append("I'm tired, so I'll keep it short")
        if t["confidence"] > 0 and t["pride"] > 0 and t["satisfaction"] < 0:
            p.test_rigor = 2
            p.reasons.append("humility check: confident but things have been failing, so I'll test harder")
        if t["clarity"] < 0:
            p.thinking_depth_delta += 1
            p.reasons.append("I'm confused, so I'll think it through more carefully")
        p.test_rigor = max(1, p.test_rigor)
        p.thinking_depth_delta = max(0, p.thinking_depth_delta)
        tones: list[str] = []
        for _, _, pole in self.active():
            word = TONE_WORDS.get(pole)
            if word and word not in tones:
                tones.append(word)
            if len(tones) == 2:
                break
        p.tone = ", ".join(tones) if tones else "friendly, clear"
        return p

    def salience(self) -> float:
        """Emotional intensity (0..1): mean of the three strongest |charges|."""
        top = sorted((abs(c) for c in self.charges), reverse=True)[:3]
        return round(sum(top) / len(top), 4) if top else 0.0

    def snapshot(self) -> dict:
        return {
            "trits": self.trit_string(),
            "mood": self.mood(),
            "mood_code": self.mood_code(),
            "active": [list(a) for a in self.active()],
            "step": self.step,
        }

    def timeline(self) -> list[tuple[int, str]]:
        return [(h["step"], h["trits"]) for h in self.history]

    # ------------------------------------------------------------------ persistence
    def to_dict(self) -> dict:
        return {
            "version": 1,
            "name": self.name,
            "personality": dict(self.personality),
            "decay": self.decay,
            "sensitivity": self.sensitivity,
            "charges": [round(c, 6) for c in self.charges],
            "trits": list(self.trits),
            "step": self.step,
            "history": list(self.history),
        }

    @classmethod
    def from_dict(cls, data: dict, log: LogFn | None = None, **overrides) -> "EmotionEngine":
        kwargs = {
            "personality": data.get("personality") or {},
            "decay": data.get("decay", 0.85),
            "sensitivity": data.get("sensitivity", 1.0),
            "name": data.get("name", "mind"),
        }
        kwargs.update({k: v for k, v in overrides.items() if v is not None})
        engine = cls(log=log, **kwargs)
        charges = data.get("charges") or []
        trits = data.get("trits") or []
        if len(charges) == len(AXES) and len(trits) == len(AXES):
            engine.charges = [clamp(float(c)) for c in charges]
            engine.trits = [int(max(-1, min(1, int(t)))) for t in trits]
        engine.step = int(data.get("step", 0))
        engine.history = [h for h in data.get("history", []) if isinstance(h, dict)][-HISTORY_CAP:]
        return engine

    def save(self, path: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False)
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str, **kwargs) -> "EmotionEngine":
        """Load saved feelings; a missing or broken file gives a fresh engine. ``kwargs`` (personality,
        decay, name, log...) override what was saved, so a new personality in the Config takes effect."""
        log = kwargs.pop("log", None)
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except (OSError, ValueError):
            return cls(log=log, **kwargs)
        return cls.from_dict(data, log=log, **kwargs)

    def __repr__(self) -> str:
        return f"<EmotionEngine {self.name!r} {self.trit_string()} mood={self.mood():+d}>"
