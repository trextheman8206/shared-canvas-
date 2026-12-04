"""Deep thinking: answering hard questions with more than one brain call.

TritMind can think at four depths. Deeper thinking costs more calls to the
language model, so it is saved for when it matters:

    depth 0  "direct"     one quick answer, reasoning mode off ......................... 1 call
    depth 1  "chain"      one answer with the model's step-by-step reasoning on ........ 1 call
    depth 2  "tree"       brainstorm several *different* approaches, score them,
                          develop the best one, critique it, revise once if needed ... 4-5 calls
    depth 3  "tree+vote"  depth 2, plus develop the runner-up approach as well;
                          a judge picks (or merges) the better answer ................ 6-7 calls

``think(question, depth=None)`` picks the depth from ``base_depth`` and the
emotions: an anxious, doubtful or confused TritMind thinks one level deeper.

Models are messy, so every JSON reply is parsed forgivingly and every optional
step has a fallback. A garbled reply makes a thought a little less thorough -
it never crashes it.

    thinker = DeepThinker(brain)
    result = thinker.think("Is 1001 a prime number?", depth=2)
    print(result.answer, result.confidence)   # confidence is a trit: -1 low, 0 medium, +1 high
    print(result.trace())                     # the whole thought process as markdown
"""
from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any

from .brains.base import Message
from .log import LogFn, ensure_log
from .textutil import _balanced_spans, extract_all_code, extract_json, first_sentence, numbered, similarity, strip_thinking, truncate

__all__ = [
    "STRATEGIES",
    "ThoughtResult",
    "DeepThinker",
    "parse_json",
    "pick_field",
    "to_score",
    "to_trit",
    "score_to_trit",
]

STRATEGIES = {0: "direct", 1: "chain", 2: "tree", 3: "tree+vote"}
EFFORT_BY_DEPTH = {0: "low", 1: "medium", 2: "high", 3: "xhigh"}
CONFIDENCE_WORDS = {1: "high", 0: "medium", -1: "low"}
DEFAULT_SCORE = 5.0  # used when the model's score can't be read
REVISE_BELOW = 7.0  # a critique score under this triggers one revision

# Fallback approaches when the model's brainstorm can't be read (or is too short).
GENERIC_APPROACHES = (
    "First principles: break the problem into small parts and reason through each one carefully",
    "Concrete example: work through a specific case first, then generalise from it",
    "Work backwards: start from what a correct answer must satisfy and derive it",
    "Analogy: map it onto a well-known solved problem and adapt that solution",
    "Elimination: list the plausible answers and rule out the wrong ones one by one",
    "Devil's advocate: find the most likely mistake first, then build an answer that avoids it",
)

DIRECT_SYSTEM = (
    "Answer the question directly, accurately and concisely. If you are not sure about something, say so "
    "instead of guessing."
)
CHAIN_SYSTEM = (
    "Think step by step. Work out what is really being asked, reason through it carefully and check your work. "
    "Then write a clear final answer that shows the key steps. Finish with one last line exactly like "
    "'Confidence: 7/10' saying how sure you are that the answer is right."
)
THINKER_SYSTEM = (
    "You are a careful, rigorous and honest thinker. You reason precisely, check your results, never invent "
    "facts, and say plainly when something is uncertain."
)
ANALYST_SYSTEM = "You are a precise, impartial analyst. Reply with ONLY the JSON that was asked for - no prose around it."
JUDGE_SYSTEM = (
    "You are an impartial judge of answers. You value correctness first, then completeness, then clarity. "
    "Follow the reply format exactly."
)
PLANNER_SYSTEM = "You are a senior software engineer who writes short, concrete, numbered plans."
DEBUGGER_SYSTEM = (
    "You are an expert Python debugger. You find the root cause of a failure - not just the symptom - and explain "
    "it briefly and precisely."
)


# --------------------------------------------------------------------------- forgiving parsers
def parse_json(text: Any, default: Any = None) -> Any:
    """The JSON object or list inside a model reply - even a messy one - or ``default``.

    First tries ``textutil.extract_json`` (code fences, trailing commas, Python
    literals), then a lenient pass that also accepts raw newlines and tabs inside
    strings, which small models often write in multi-line values.
    """
    if text is None:
        return default
    text = str(text)
    value = extract_json(text, default=None)
    if value is not None:
        return value
    visible, _ = strip_thinking(text)
    candidates = [code for _, code in extract_all_code(visible)]
    candidates += sorted(_balanced_spans(visible, "{", "}"), key=len, reverse=True)
    candidates += sorted(_balanced_spans(visible, "[", "]"), key=len, reverse=True)
    for cand in candidates:
        cand = re.sub(r",\s*([}\]])", r"\1", (cand or "").strip())
        if not cand:
            continue
        try:
            value = json.loads(cand, strict=False)
        except Exception:
            continue
        if isinstance(value, (dict, list)):
            return value
    return default


def pick_field(data: Any, *keys: str) -> Any:
    """The first present, non-blank value among ``keys`` in a dict (keys compared case-insensitively)."""
    if not isinstance(data, dict):
        return None
    lowered = {str(k).strip().lower(): v for k, v in data.items()}
    for key in keys:
        value = lowered.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        return value
    return None


_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")
_SCORE_WORDS = {
    "perfect": 10.0, "excellent": 9.0, "high": 8.5, "great": 8.5, "good": 7.5, "solid": 7.0, "medium": 6.0,
    "ok": 6.0, "okay": 6.0, "moderate": 6.0, "fair": 5.0, "average": 5.0, "mixed": 5.0, "weak": 3.5,
    "low": 3.0, "poor": 3.0, "bad": 2.5, "wrong": 1.5, "terrible": 1.0,
}


def to_score(value: Any) -> float | None:
    """A 0-10 score from whatever the model wrote: ``7``, ``7.5``, ``"7/10"``, ``"85%"``, ``"high"``...

    Returns ``None`` when there is no score to be found.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dict):
        return to_score(pick_field(value, "score", "value", "rating"))
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip().lower()
        match = _NUMBER.search(text)
        if match is None:
            for word in reversed(re.findall(r"[a-z]+", text)):
                if word in _SCORE_WORDS:
                    return _SCORE_WORDS[word]
            return None
        number = float(match.group())
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if 10 < number <= 100:  # a percentage or a 0-100 scale
        number /= 10
    return round(max(0.0, min(10.0, number)), 2)


_POSITIVE = frozenset(
    "approve approved accept accepted lgtm good great fine ok okay correct right yes true pass passed agree agreed "
    "agrees support supports supported positive keep valid real".split()
)
_NEGATIVE = frozenset(
    "reject rejected wrong bad incorrect no false fail failed disagree disagreed disagrees oppose opposed dispute "
    "disputed negative invalid block blocked refuted bogus".split()
)
_NEUTRAL = frozenset("revise unsure neutral maybe mixed partial partly unknown abstain meh unclear undecided improve better".split())


def to_trit(value: Any) -> int | None:
    """Read a trit from a model's answer: ``1``/``"+1"``/``"agree"``/``True`` -> +1, ``"unsure"`` -> 0, ...

    Returns ``None`` when nothing trit-like is found.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else -1
    if isinstance(value, (int, float)):
        if value != value:
            return None
        return 1 if value > 1 / 3 else -1 if value < -1 / 3 else 0
    if isinstance(value, dict):
        return to_trit(pick_field(value, "stance", "vote", "value", "verdict", "trit"))
    text = str(value).strip().lower()
    if not text:
        return None
    try:
        return to_trit(float(text.rstrip(". ")))
    except ValueError:
        pass
    for word in re.findall(r"[a-z]+", text):
        if word in _NEGATIVE:
            return -1
        if word in _POSITIVE:
            return 1
        if word in _NEUTRAL:
            return 0
    return None


def score_to_trit(score: float | None) -> int:
    """Confidence trit from a 0-10 score: >= 8 -> +1 (high), <= 4 -> -1 (low), otherwise 0."""
    if score is None:
        return 0
    return 1 if score >= 8 else -1 if score <= 4 else 0


def _trit_label(trit: int) -> str:
    return f"{trit:+d} ({CONFIDENCE_WORDS.get(trit, '?')})" if trit else "0 (medium)"


def _one_line(value: Any, limit: int = 300) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value if v not in (None, ""))
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _answer_text(reply: Any) -> str:
    """The visible answer of a ``BrainReply`` - or its reasoning when the answer is empty."""
    text = (getattr(reply, "text", "") or "").strip()
    return text or (getattr(reply, "thinking", "") or "").strip()


def _join(*parts: str) -> str:
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def _block(text: str) -> str:
    return f"{text}\n\n" if text else ""


_LIST_LINE = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+(.+?)\s*$", re.M)


def _list_lines(text: str) -> list[str]:
    visible, _ = strip_thinking(text or "")
    return [m.group(1).strip() for m in _LIST_LINE.finditer(visible) if m.group(1).strip()]


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else None
    text = str(value).strip()
    if len(text) > 14:
        return None
    match = re.search(r"\d+", text)
    return int(match.group()) if match else None


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, (list, tuple, dict)):
        return bool(value)
    return str(value).strip().lower() in ("true", "yes", "y", "1", "high", "serious", "critical", "major")


_CONFIDENCE_LINE = re.compile(r"^[\s*_>#-]*confidence[\s*_]*(?:level)?[\s*_]*[:=-]\s*(.+)$", re.I)


def _pop_confidence(text: str) -> tuple[str, float | None]:
    """Remove a trailing ``Confidence: 7/10`` line; return ``(text, score or None)``."""
    lines = (text or "").rstrip().splitlines()
    checked = 0
    for idx in range(len(lines) - 1, -1, -1):
        line = lines[idx].strip()
        if not line:
            continue
        checked += 1
        match = _CONFIDENCE_LINE.match(line)
        if match:
            score = to_score(match.group(1).strip(" *_."))
            if score is not None:
                del lines[idx]
                return "\n".join(lines).rstrip(), score
        if checked >= 3:
            break
    return (text or "").strip(), None


def _salvage_score(raw: str) -> float | None:
    visible, _ = strip_thinking(raw or "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:/|out of)\s*10\b", visible, re.I)
    if match:
        return to_score(match.group(1))
    match = re.search(r"\bscore\W{0,4}(\d+(?:\.\d+)?)", visible, re.I)
    return to_score(match.group(1)) if match else None


# --------------------------------------------------------------------------- normalising model JSON
def _approach_text(item: Any) -> str:
    if isinstance(item, str):
        return _one_line(item, 300)
    if isinstance(item, dict):
        name = _one_line(pick_field(item, "approach", "name", "title", "method", "strategy"), 120)
        idea = _one_line(pick_field(item, "idea", "description", "how", "details", "summary", "explanation", "plan"), 260)
        if name and idea and idea.lower() != name.lower():
            return f"{name}: {idea}"
        return name or idea
    return ""


def _normalise_approaches(data: Any, raw: str, n: int) -> list[str]:
    """``n`` distinct approach descriptions; padded with generic strategies when the model gave fewer."""
    items: list = []
    if isinstance(data, dict):
        inner = pick_field(data, "approaches", "ideas", "options", "branches", "strategies", "methods")
        if isinstance(inner, list):
            items = inner
        elif pick_field(data, "approach", "name", "title", "idea") is not None:
            items = [data]
        else:
            items = [v for v in data.values() if isinstance(v, (str, dict))]
    elif isinstance(data, list):
        items = data
    else:
        items = _list_lines(raw)
    out: list[str] = []
    for item in items:
        text = _approach_text(item)
        if text and all(similarity(text, seen) < 0.8 for seen in out):
            out.append(text)
        if len(out) >= n:
            break
    for generic in GENERIC_APPROACHES:
        if len(out) >= n:
            break
        if all(similarity(generic, seen) < 0.8 for seen in out):
            out.append(generic)
    return out[:n]


def _normalise_scores(data: Any, n: int) -> dict[int, tuple[float | None, str]]:
    """Map approach position (0-based) -> (score or None, critique) from many reply shapes."""
    items: list = []
    if isinstance(data, dict):
        inner = pick_field(data, "scores", "ratings", "approaches", "results", "evaluations")
        if isinstance(inner, list):
            items = inner
        else:  # {"1": 7, "2": {"score": 5, "critique": "..."}}
            for key, value in data.items():
                match = re.search(r"\d+", str(key))
                if match:
                    entry = dict(value) if isinstance(value, dict) else {"score": value}
                    entry.setdefault("index", int(match.group()))
                    items.append(entry)
    elif isinstance(data, list):
        items = data
    parsed = []
    for pos, item in enumerate(items):
        if isinstance(item, dict):
            idx = _to_int(pick_field(item, "index", "approach", "id", "number", "n", "idx", "option"))
            score = to_score(pick_field(item, "score", "rating", "value", "points", "grade"))
            critique = _one_line(pick_field(item, "critique", "reason", "comment", "why", "note", "feedback", "notes"), 300)
        else:
            idx, score, critique = None, to_score(item), ""
        parsed.append((pos, idx, score, critique))
    zero_based = any(idx == 0 for _, idx, _, _ in parsed)
    out: dict[int, tuple[float | None, str]] = {}
    for pos, idx, score, critique in parsed:
        i = pos if idx is None else (idx if zero_based else idx - 1)
        if not 0 <= i < n or i in out:
            i = pos
        if 0 <= i < n and i not in out:
            out[i] = (score, critique)
    return out


_SERIOUS_PREFIX = ("serious", "critical", "major", "fatal", "severe", "wrong", "incorrect")


def _normalise_critique(data: Any, raw: str) -> dict:
    """``{"score", "flaws", "verdict", "serious", "parsed"}`` from a critique reply of any shape."""
    score: float | None = None
    verdict: int | None = None
    flaws: list[str] = []
    serious = False
    if isinstance(data, list):  # a bare list of flaws
        data = {"flaws": data}
    if isinstance(data, dict):
        score = to_score(pick_field(data, "score", "rating", "grade", "quality"))
        raw_flaws = pick_field(data, "flaws", "issues", "problems", "errors", "weaknesses", "mistakes")
        if isinstance(raw_flaws, (str, dict)):
            raw_flaws = [raw_flaws]
        for item in raw_flaws if isinstance(raw_flaws, list) else []:
            if isinstance(item, dict):
                text = _one_line(pick_field(item, "flaw", "text", "issue", "description", "problem", "detail", "title"), 300)
                is_serious = _truthy(pick_field(item, "serious", "severity", "critical", "major") or False)
            else:
                text = _one_line(item, 300)
                is_serious = text.lower().startswith(_SERIOUS_PREFIX)
            if text:
                flaws.append(text)
                serious = serious or is_serious
        flag = pick_field(data, "serious", "serious_flaw", "serious_flaws", "has_serious_flaw", "critical")
        if isinstance(flag, list):
            for item in flag:
                text = _one_line(item, 300)
                if text and text not in flaws:
                    flaws.append(text)
        if flag is not None:
            serious = serious or _truthy(flag)
        verdict = to_trit(pick_field(data, "verdict", "judgement", "judgment", "assessment", "overall"))
    else:
        score = _salvage_score(raw)
        if score is not None:
            flaws = _list_lines(raw)[:6]
    parsed = score is not None
    if score is None and verdict is not None:
        score, parsed = {1: 8.0, 0: 6.0, -1: 3.0}[verdict], True
    if score is None:
        score = DEFAULT_SCORE
    if verdict is None:
        verdict = score_to_trit(score) if parsed else 0
    return {"score": score, "flaws": flaws[:8], "verdict": verdict, "serious": bool(serious), "parsed": parsed}


_MERGED_MARK = re.compile(r"[*_#\s]*MERGED[ \t]+ANSWER[ \t]*[*_]*[ \t]*:?[ \t]*[*_]*", re.I)


def _norm_winner(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return {1: "A", 2: "B"}.get(int(value))
    text = str(value).strip().lower().strip(" .!\"'*")
    if any(w in text for w in ("merge", "both", "combin")):
        return "merge"
    if re.fullmatch(r"(answer\s*)?a|1|first|answer 1", text):
        return "A"
    if re.fullmatch(r"(answer\s*)?b|2|second|answer 2", text):
        return "B"
    return None


def _parse_judgement(text: str) -> dict:
    visible, _ = strip_thinking(text or "")
    match = _MERGED_MARK.search(visible)
    head, merged = (visible[: match.start()], visible[match.end() :]) if match else (visible, "")
    data = parse_json(head) if head.strip() else None
    if not isinstance(data, dict):
        data = parse_json(visible)
    if not isinstance(data, dict):
        data = {}
    score = to_score(pick_field(data, "score", "rating", "quality"))
    if score is None:
        score = to_score(pick_field(data, "confidence", "certainty"))
    return {
        "winner": _norm_winner(pick_field(data, "winner", "choice", "pick", "better", "best", "decision")),
        "score": score,
        "reason": _one_line(pick_field(data, "reason", "why", "explanation", "rationale"), 300),
        "merged": merged.strip(),
    }


def _critique_text(crit: dict) -> str:
    if not crit.get("parsed"):
        return "(the critique could not be read - no revision)"
    flaws = "\n".join(f"- {f}" for f in crit.get("flaws", [])) or "- no flaws found"
    serious = " (serious!)" if crit.get("serious") else ""
    return f"score {crit['score']:g}/10{serious}\n{flaws}"


def _with_line_numbers(code: str) -> str:
    lines = (code or "").splitlines()
    width = len(str(len(lines))) if lines else 1
    return "\n".join(f"{i:>{width}} | {line}" for i, line in enumerate(lines, 1))


# --------------------------------------------------------------------------- results
@dataclass
class ThoughtResult:
    """The outcome of :meth:`DeepThinker.think`: the answer plus how it was reached."""

    question: str
    answer: str
    depth: int
    strategy: str  # "direct" | "chain" | "tree" | "tree+vote"
    steps: list = field(default_factory=list)  # [{"stage": str, "content": str}]
    confidence: int = 0  # trit: -1 low, 0 medium, +1 high
    candidates: list = field(default_factory=list)  # [{"approach": str, "score": float, "critique": str}]
    calls: int = 0  # brain calls used
    seconds: float = 0.0

    def trace(self) -> str:
        """The whole thought process as readable markdown."""
        lines = [f"## \U0001f4ad Deep thought - depth {self.depth} ({self.strategy})", "", f"**Question:** {self.question}", ""]
        if self.candidates:
            lines.append("### Approaches considered")
            for i, cand in enumerate(self.candidates, 1):
                mark = " - ⭐ developed" if i == 1 and self.depth >= 2 else " - \U0001f948 also developed" if i == 2 and self.depth >= 3 else ""
                score = cand.get("score", "?")
                score_txt = f"{score:g}" if isinstance(score, (int, float)) else str(score)
                lines.append(f"{i}. **{cand.get('approach', '')}** ({score_txt}/10){mark}")
                if cand.get("critique"):
                    lines.append(f"   _{cand['critique']}_")
            lines.append("")
        if self.steps:
            lines.append("### Thinking steps")
            for step in self.steps:
                lines += [f"**{step.get('stage', '')}**", "", str(step.get("content", "")).strip(), ""]
        lines += ["### Answer", "", (self.answer or "").strip(), ""]
        lines.append(f"_Confidence: {_trit_label(self.confidence)} · {self.calls} brain call(s) · {self.seconds:.1f}s_")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return asdict(self)


class _Run:
    """Book-keeping for one thought: brain calls made and the steps taken (thread-safe)."""

    def __init__(self) -> None:
        self.calls = 0
        self.steps: list[dict] = []
        self._lock = threading.Lock()

    def count(self) -> None:
        with self._lock:
            self.calls += 1

    def step(self, stage: str, content: str) -> None:
        with self._lock:
            self.steps.append({"stage": stage, "content": content})


# --------------------------------------------------------------------------- the thinker
class DeepThinker:
    """Thinks harder when it matters: direct -> chain -> tree -> tree+vote.

    Args:
        brain: the language model (any ``Brain``).
        emotions: optional ``EmotionEngine``; its behaviour policy can deepen thinking
            and widen the brainstorm, and the final confidence is *felt*.
        memory: optional ``MemoryStore``; the 3 most relevant memories are added to the context.
        log: progress log (kind ``"think"``).
        branches: how many approaches to brainstorm at depth >= 2 (2-6).
        base_depth: the depth used when ``think(depth=None)`` (0-3).
    """

    def __init__(self, brain: Any, emotions: Any = None, memory: Any = None, log: LogFn | None = None, branches: int = 3, base_depth: int = 1):
        self.brain = brain
        self.emotions = emotions
        self.memory = memory
        self.log = ensure_log(log)
        try:
            branches = int(branches)
        except (TypeError, ValueError):
            branches = 3
        try:
            base_depth = int(base_depth)
        except (TypeError, ValueError):
            base_depth = 1
        self.branches = max(2, min(6, branches))
        self.base_depth = max(0, min(3, base_depth))

    # ---------------------------------------------------------------- public API
    def think(self, question: str, depth: int | None = None, context: str = "", system: str = "") -> ThoughtResult:
        """Answer ``question`` at the given depth (``None`` = base depth adjusted by the emotions).

        ``context`` is extra information to use; ``system`` an optional persona/system
        prompt that is put in front of every stage's own instructions.
        """
        started = time.time()
        question = str(question or "").strip()
        depth = self.resolve_depth(depth)
        strategy = STRATEGIES[depth]
        if not question:
            return ThoughtResult(question="", answer="There is no question to think about yet - ask me something!", depth=depth, strategy=strategy)
        run = _Run()
        system = str(system or "")
        self.log("thinker", f"thinking at depth {depth} ({strategy}): {first_sentence(question, 120)}", "think")
        ctx = self._context(run, question, str(context or ""))
        candidates: list = []
        if depth == 0:
            answer, confidence = self._think_direct(run, question, ctx, system), 0
        elif depth == 1:
            answer, confidence = self._think_chain(run, question, ctx, system)
        else:
            answer, confidence, candidates = self._think_tree(run, question, ctx, system, depth)
        if not answer.strip():
            answer, confidence = "(I could not come up with an answer - the language model returned nothing.)", -1
        result = ThoughtResult(
            question=question,
            answer=answer,
            depth=depth,
            strategy=strategy,
            steps=run.steps,
            confidence=confidence,
            candidates=candidates,
            calls=run.calls,
            seconds=round(time.time() - started, 2),
        )
        self._feel_confidence(confidence)
        self.log("thinker", f"done - confidence {_trit_label(confidence)} after {run.calls} brain call(s), {result.seconds:.1f}s", "think")
        return result

    def resolve_depth(self, depth: int | None = None) -> int:
        """``depth`` clamped to 0..3; ``None`` -> ``base_depth`` + the emotions' ``thinking_depth_delta``."""
        if depth is None:
            delta = 0
            behavior = self._behavior()
            if behavior is not None:
                try:
                    delta = int(getattr(behavior, "thinking_depth_delta", 0) or 0)
                except (TypeError, ValueError):
                    delta = 0
            depth = self.base_depth + delta
        try:
            depth = int(depth)
        except (TypeError, ValueError):
            depth = self.base_depth
        return max(0, min(3, depth))

    def plan(self, task: str, context: str = "") -> str:
        """A short numbered step plan for ``task`` (one brain call)."""
        prompt = (
            "=== PLAN ===\n"
            f"TASK:\n{str(task or '').strip()}\n\n"
            + _block(str(context or "").strip())
            + "Write a short numbered plan (3-8 steps) for solving this task: what to build and in what order, the edge "
            "cases to handle, and how to test it. Be concrete. No code."
        )
        reply = self.brain.chat([Message.system(PLANNER_SYSTEM), Message.user(prompt)], temperature=0.3, thinking=False, effort="medium")
        plan = self._numbered_plan(_answer_text(reply))
        steps = sum(1 for line in plan.splitlines() if re.match(r"\s*\d+[.)]\s", line))
        self.log("thinker", f"made a plan ({steps or 'free-form'} steps)", "think")
        return plan

    def reflect_on_error(self, task: str, code: str, error: str, lessons: str = "") -> str:
        """Root-cause analysis of a failure plus a concrete fix plan (reasoning mode on).

        ``lessons`` is the lessons-from-past-bugs block; the reflection says which one applies, if any.
        """
        lessons = str(lessons or "").strip()
        lesson_ask = (
            "which of the lessons above applies (quote its number), or 'none'."
            if lessons
            else "a one-sentence rule (starting with Always/Never/Check) that would have prevented this bug."
        )
        prompt = (
            "=== REFLECT ON ERROR ===\n"
            f"TASK:\n{str(task or '').strip()}\n\n"
            f"CODE (with line numbers):\n{_with_line_numbers(truncate(str(code or ''), 12000, 3000))}\n\n"
            f"WHAT HAPPENED WHEN IT RAN:\n{truncate(str(error or ''), 4000, 1500)}\n\n"
            + _block(lessons)
            + "Find the ROOT CAUSE - not just the symptom. Reply in three short parts:\n"
            "1. Root cause: what exactly is wrong, and on which line(s).\n"
            f"2. Lesson: {lesson_ask}\n"
            "3. Fix plan: concrete numbered steps to fix it (don't rewrite the whole program)."
        )
        reply = self.brain.chat([Message.system(DEBUGGER_SYSTEM), Message.user(prompt)], thinking=True, effort="high")
        text = _answer_text(reply)
        self.log("thinker", f"reflected on the error: {first_sentence(text, 160)}", "think")
        return text

    def critique(self, question: str, answer: str) -> dict:
        """Strictly critique ``answer``: ``{"score": 0-10, "flaws": [str], "verdict": trit, "serious": bool, "parsed": bool}``.

        ``parsed`` is False when the model's reply could not be read (the other values are then neutral defaults).
        """
        return self._critique(_Run(), str(question or ""), str(answer or ""))

    # ---------------------------------------------------------------- strategies
    def _think_direct(self, run: _Run, question: str, ctx: str, system: str) -> str:
        prompt = f"{ctx}\n\nQUESTION:\n{question}" if ctx else question
        reply = self._chat(run, _join(system, DIRECT_SYSTEM), prompt, thinking=False, effort=EFFORT_BY_DEPTH[0])
        return _answer_text(reply)

    def _think_chain(self, run: _Run, question: str, ctx: str, system: str) -> tuple[str, int]:
        prompt = f"{ctx}\n\nQUESTION:\n{question}" if ctx else question
        reply = self._chat(run, _join(system, CHAIN_SYSTEM), prompt, thinking=True, effort=EFFORT_BY_DEPTH[1])
        reasoning = (getattr(reply, "thinking", "") or "").strip()
        if reasoning:
            run.step("reasoning", truncate(reasoning, 8000, 2000))
        answer, self_score = _pop_confidence(_answer_text(reply))
        if self_score is None:
            return answer, 0
        run.step("self-assessment", f"the model rates its own answer {self_score:g}/10")
        return answer, score_to_trit(self_score)

    def _think_tree(self, run: _Run, question: str, ctx: str, system: str, depth: int) -> tuple[str, int, list]:
        effort = EFFORT_BY_DEPTH[depth]
        n, temperature = self._branching()
        approaches = self._approaches(run, question, ctx, n, temperature)
        candidates = self._score(run, question, ctx, approaches)
        best = candidates[0]
        runner_up = candidates[1] if depth >= 3 and len(candidates) > 1 else None

        pool = future = None
        if runner_up is not None and getattr(self.brain, "supports_parallel", False):
            # the runner-up doesn't depend on the best answer, so a parallel-safe brain develops both at once
            self.log("thinker", f"also developing the runner-up (in parallel): {first_sentence(runner_up['approach'], 100)}", "think")
            pool = ThreadPoolExecutor(max_workers=1)
            future = pool.submit(self._develop, run, question, ctx, system, runner_up, effort)
        try:
            self.log("thinker", f"developing the best approach: {first_sentence(best['approach'], 100)}", "think")
            draft, reasoning = self._develop(run, question, ctx, system, best, effort)
            self._record(run, f"develop: {best['approach']}", draft, reasoning)
            crit = self._critique(run, question, draft)
            run.step("critique", _critique_text(crit))
            answer = draft
            if crit["parsed"] and (crit["score"] < REVISE_BELOW or crit["serious"]):
                why = "found a serious flaw" if crit["serious"] else f"gave only {crit['score']:g}/10"
                self.log("thinker", f"the critic {why} - revising once", "think")
                revised = self._revise(run, question, ctx, system, draft, crit, effort)
                if revised:
                    answer = revised
            final_score = crit["score"] if crit["parsed"] else None
            if runner_up is not None:
                alternative = self._runner_up(run, question, ctx, system, runner_up, effort, future)
                if alternative:
                    judged = self._judge(run, question, answer, best, alternative, runner_up)
                    answer = judged["answer"] or answer
                    if judged["score"] is not None:
                        final_score = judged["score"]
        finally:
            if pool is not None:
                pool.shutdown(wait=True)
        return answer, (score_to_trit(final_score) if final_score is not None else 0), candidates

    # ---------------------------------------------------------------- tree stages
    def _approaches(self, run: _Run, question: str, ctx: str, n: int, temperature: float) -> list[str]:
        prompt = (
            "=== THINKING: APPROACHES ===\n"
            + _block(ctx)
            + f"QUESTION:\n{question}\n\n"
            f"Propose {n} genuinely DIFFERENT approaches to answering this question - different methods or angles, "
            "not rewordings of one idea. Do not answer the question yet.\n"
            f"Reply with ONLY a JSON list of {n} objects: "
            '[{"approach": "<short name>", "idea": "<one or two sentences: how it works>"}]'
        )
        data, raw = self._ask_json(run, prompt, "brainstorm", temperature=temperature)
        approaches = _normalise_approaches(data, raw, n)
        run.step("approaches", numbered(approaches))
        self.log("thinker", f"brainstormed {len(approaches)} approaches", "think")
        return approaches

    def _score(self, run: _Run, question: str, ctx: str, approaches: list[str]) -> list[dict]:
        listing = numbered(approaches)
        prompt = (
            "=== THINKING: SCORE APPROACHES ===\n"
            + _block(ctx)
            + f"QUESTION:\n{question}\n\nCANDIDATE APPROACHES:\n{listing}\n\n"
            "For EACH approach, judge how likely it is to lead to a correct, complete answer.\n"
            'Reply with ONLY a JSON list: [{"index": <approach number>, "score": <0-10>, "critique": "<one sentence>"}]'
        )
        data, _ = self._ask_json(run, prompt, "scoring", temperature=0.1)
        scores = _normalise_scores(data, len(approaches))
        candidates = []
        for i, approach in enumerate(approaches):
            score, critique = scores.get(i, (None, ""))
            candidates.append({"approach": approach, "score": DEFAULT_SCORE if score is None else score, "critique": critique or "(not scored)"})
        order = sorted(range(len(candidates)), key=lambda i: (-candidates[i]["score"], i))
        ranked = [candidates[i] for i in order]
        run.step("scores", "\n".join(f"{c['score']:g}/10 - {c['approach']} - {c['critique']}" for c in ranked))
        self.log("thinker", f"best approach scores {ranked[0]['score']:g}/10: {first_sentence(ranked[0]['approach'], 90)}", "think")
        return ranked

    def _develop(self, run: _Run, question: str, ctx: str, system: str, cand: dict, effort: str) -> tuple[str, str]:
        critique = str(cand.get("critique") or "")
        note = f"(A reviewer's note on this approach: {critique})\n" if critique and not critique.startswith("(") else ""
        prompt = (
            "=== THINKING: DEVELOP ===\n"
            + _block(ctx)
            + f"QUESTION:\n{question}\n\nAPPROACH TO USE:\n{cand['approach']}\n{note}\n"
            "Follow this approach carefully and write the complete final answer. Show the key reasoning briefly, check "
            "the result, and make the final answer easy to find."
        )
        reply = self._chat(run, _join(system, THINKER_SYSTEM), prompt, thinking=True, effort=effort)
        return _answer_text(reply), (getattr(reply, "thinking", "") or "").strip()

    def _critique(self, run: _Run, question: str, answer: str) -> dict:
        prompt = (
            "=== THINKING: CRITIQUE ===\n"
            f"QUESTION:\n{question}\n\nANSWER TO CHECK:\n{truncate(answer, 12000, 3000)}\n\n"
            "Critique this answer strictly but fairly: is it correct, complete and clear? List concrete flaws (an empty "
            "list if there are none). A flaw is serious if it makes the answer wrong or misleading.\n"
            'Reply with ONLY JSON: {"score": <0-10>, "flaws": ["<flaw>"], "serious": <true|false>, '
            '"verdict": <1 = good as it is, 0 = could be better, -1 = wrong>}'
        )
        data, raw = self._ask_json(run, prompt, "critique", temperature=0.1)
        crit = _normalise_critique(data, raw)
        if crit["parsed"]:
            self.log("thinker", f"critique: {crit['score']:g}/10, {len(crit['flaws'])} flaw(s){' - serious!' if crit['serious'] else ''}", "think")
        return crit

    def _revise(self, run: _Run, question: str, ctx: str, system: str, draft: str, crit: dict, effort: str) -> str:
        flaws = "\n".join(f"- {f}" for f in crit["flaws"]) or "- (no specific flaws were listed - make it more correct, complete and clear)"
        prompt = (
            "=== THINKING: REVISE ===\n"
            + _block(ctx)
            + f"QUESTION:\n{question}\n\nDRAFT ANSWER:\n{draft}\n\n"
            f"A strict critic scored it {crit['score']:g}/10 and found these flaws:\n{flaws}\n\n"
            "Write an improved, complete final answer that fixes every real flaw and keeps what was already right. "
            "Output only the improved answer."
        )
        try:
            reply = self._chat(run, _join(system, THINKER_SYSTEM), prompt, thinking=True, effort=effort)
        except Exception as exc:
            self.log("thinker", f"revision failed ({type(exc).__name__}: {exc}) - keeping the draft", "warn")
            return ""
        text = _answer_text(reply)
        self._record(run, "revision", text, (getattr(reply, "thinking", "") or "").strip())
        return text

    def _runner_up(self, run: _Run, question: str, ctx: str, system: str, cand: dict, effort: str, future: Any) -> str:
        try:
            if future is not None:
                text, reasoning = future.result()
            else:
                self.log("thinker", f"also developing the runner-up: {first_sentence(cand['approach'], 100)}", "think")
                text, reasoning = self._develop(run, question, ctx, system, cand, effort)
        except Exception as exc:
            self.log("thinker", f"the runner-up failed ({type(exc).__name__}: {exc}) - skipping the vote", "warn")
            return ""
        self._record(run, f"runner-up: {cand['approach']}", text, reasoning)
        return text

    def _judge(self, run: _Run, question: str, a_text: str, a_cand: dict, b_text: str, b_cand: dict) -> dict:
        prompt = (
            "=== THINKING: JUDGE ===\n"
            f"QUESTION:\n{question}\n\n"
            f"ANSWER A (approach: {a_cand['approach']}):\n{truncate(a_text, 10000, 2500)}\n\n"
            f"ANSWER B (approach: {b_cand['approach']}):\n{truncate(b_text, 10000, 2500)}\n\n"
            "Decide which answer is better - more correct, complete and clear - or merge the best parts of both.\n"
            'Start your reply with ONLY this JSON: {"winner": "A" | "B" | "merge", "score": <0-10: quality of the final '
            'answer>, "confidence": "high" | "medium" | "low", "reason": "<one sentence>"}\n'
            'If the winner is "merge", continue after the JSON with a line "MERGED ANSWER:" and then the complete merged answer.'
        )
        try:
            reply = self._chat(run, JUDGE_SYSTEM, prompt, thinking=True, effort="high")
        except Exception as exc:
            self.log("thinker", f"the judge failed ({type(exc).__name__}: {exc}) - keeping answer A", "warn")
            return {"answer": a_text, "score": None}
        verdict = _parse_judgement(getattr(reply, "text", "") or "")
        winner = verdict["winner"]
        if winner == "merge" and verdict["merged"]:
            answer, label = verdict["merged"], "merged both answers"
        elif winner == "merge":
            answer, label = a_text, "wanted a merge but wrote none - keeping A"
        elif winner == "B":
            answer, label = b_text, "picked the runner-up (B)"
        elif winner == "A":
            answer, label = a_text, "picked the best-scored approach (A)"
        else:
            answer, label = a_text, "could not decide - keeping A"
        score_txt = f"{verdict['score']:g}/10" if verdict["score"] is not None else "no score"
        run.step("judge", f"{label}; {score_txt}" + (f"; {verdict['reason']}" if verdict["reason"] else ""))
        self.log("thinker", f"the judge {label} ({score_txt})", "think")
        return {"answer": answer, "score": verdict["score"]}

    # ---------------------------------------------------------------- plumbing
    def _chat(self, run: _Run, system: str, prompt: str, *, thinking: bool, temperature: float | None = None, effort: str | None = None) -> Any:
        run.count()
        messages = ([Message.system(system)] if system else []) + [Message.user(prompt)]
        return self.brain.chat(messages, temperature=temperature, thinking=thinking, effort=effort)

    def _ask_json(self, run: _Run, prompt: str, stage: str, temperature: float = 0.2) -> tuple[Any, str]:
        """One JSON-answer call. Never raises: a failed call or unreadable reply gives ``(None, raw)``."""
        try:
            reply = self._chat(run, ANALYST_SYSTEM, prompt, thinking=False, temperature=temperature, effort="low")
        except Exception as exc:
            self.log("thinker", f"{stage}: the brain call failed ({type(exc).__name__}: {exc}) - using a fallback", "warn")
            return None, ""
        raw = getattr(reply, "text", "") or ""
        data = parse_json(raw)
        if data is None and getattr(reply, "thinking", ""):
            data = parse_json(reply.thinking)
        if data is None:
            self.log("thinker", f"{stage}: couldn't read the model's JSON - using a fallback", "warn")
        return data, raw

    def _record(self, run: _Run, stage: str, text: str, reasoning: str) -> None:
        if reasoning:
            run.step(f"{stage} (reasoning)", truncate(reasoning, 6000, 1500))
        run.step(stage, text)

    def _context(self, run: _Run, question: str, context: str) -> str:
        """Top-3 relevant memories (any kind) first, then the caller's context."""
        parts = []
        if self.memory is not None:
            try:
                hits = list(self.memory.search(question, k=3))[:3]
            except Exception as exc:
                self.log("thinker", f"memory search failed ({type(exc).__name__}: {exc})", "warn")
                hits = []
            lines = []
            for hit in hits:
                item = hit[0] if isinstance(hit, (tuple, list)) else hit
                text = _one_line(getattr(item, "text", item), 400)
                if text:
                    lines.append(f"- [{getattr(item, 'kind', 'memory')}] {text}")
            if lines:
                block = "THINGS YOU REMEMBER THAT MAY HELP:\n" + "\n".join(lines)
                parts.append(block)
                run.step("memory", block)
                self.log("thinker", f"recalled {len(lines)} related memor{'y' if len(lines) == 1 else 'ies'}", "memory")
        if context.strip():
            parts.append("CONTEXT:\n" + context.strip())
        return "\n\n".join(parts)

    def _behavior(self) -> Any:
        if self.emotions is None:
            return None
        try:
            return self.emotions.behavior()
        except Exception:
            return None

    def _branching(self) -> tuple[int, float]:
        """How many approaches to brainstorm, and how adventurous: curiosity widens the search."""
        n, temperature = self.branches, 0.9
        behavior = self._behavior()
        if behavior is not None:
            if getattr(behavior, "explore_alternatives", False):
                n = min(6, n + 1)
            try:
                temperature += float(getattr(behavior, "temperature_delta", 0.0) or 0.0)
            except (TypeError, ValueError):
                pass
        return n, max(0.2, min(1.3, temperature))

    def _feel_confidence(self, confidence: int) -> None:
        if not self.emotions or not confidence:
            return
        try:
            self.emotions.feel("confusing_input" if confidence < 0 else "learned_something", 0.5)
        except Exception:  # emotions must never break thinking
            pass

    @staticmethod
    def _numbered_plan(text: str) -> str:
        text = (text or "").strip()
        lines = text.splitlines()
        if any(re.match(r"\s*\d+[.)]\s+", line) for line in lines):
            return text
        bullets = [m.group(1).strip() for m in (re.match(r"\s*[-*•]\s+(.*)", line) for line in lines) if m and m.group(1).strip()]
        if len(bullets) >= 2:
            return numbered(bullets)
        return text
