"""The Council: five AI critics who review code, prove bugs with failing tests,
argue about each other's claims, and vote.

    🏛️ Archie - architecture: design, structure, readability, naming
    🐛 Rex    - bug hunter: correctness and edge cases; writes failing tests to PROVE bugs
    ⚡ Blitz  - optimizer: speed, complexity, memory
    🛡️ Vault  - security: input validation, secrets, injection, unsafe calls
    🧭 Sage   - pragmatist: does it actually solve the task? simplicity, over-engineering

How a session goes:

1. **Evidence** - the code (or its tests) is run in the sandbox; everyone sees the result.
2. **Opening statements** - each critic reviews alone and may attach a test that should
   FAIL if their bug claim is real.
3. **Proof** - those tests are run. A failing test *proves* the claim (+1); a passing
   test *refutes* it (-1).
4. **The fight** - in each following round every critic takes a ternary stance on every
   other critic's issue: +1 agree, 0 unsure, -1 disagree - and says why, in character.
   Each critic has its own ternary emotions: being disagreed with makes them mad,
   being proven right makes them proud.
5. **Judgement** - plain code, not a language model, tallies support, evidence and votes.

Proven or strongly supported issues become lessons for the bug memory.
"""
from __future__ import annotations

import re
import statistics
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .brains.base import Message
from .log import LogFn, ensure_log
from .memory import detect_tags
from .textutil import extract_code, extract_json, first_sentence, truncate
from .trits import quantize

SEVERITY_WEIGHT = {"high": 3, "medium": 2, "low": 1}
VOTE_TRIT = {"approve": 1, "revise": 0, "reject": -1}
CRITIC_MAX_TOKENS = 1400


@dataclass
class Critic:
    key: str
    name: str
    emoji: str
    role: str
    focus: str
    style: str
    personality: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.emoji} {self.name}"


CRITICS: list[Critic] = [
    Critic("architect", "Archie", "🏛️", "Architect", "design, structure, readability, naming, modularity",
           "principled and a little pompous about clean code; quotes design principles", {"patience": 1, "trust": 1}),
    Critic("bughunter", "Rex", "🐛", "Bug Hunter", "correctness, edge cases, error handling",
           "relentless and suspicious; never believes code works until a test proves it", {"curiosity": 1, "trust": -1}),
    Critic("optimizer", "Blitz", "⚡", "Optimizer", "performance, algorithmic complexity, memory use",
           "an impatient speed freak who counts every loop", {"energy": 1, "patience": -1}),
    Critic("security", "Vault", "🛡️", "Security Guard", "security, input validation, secrets, injection, unsafe calls like eval or shell=True",
           "paranoid and blunt; assumes every input is an attack", {"courage": -1, "trust": -1}),
    Critic("pragmatist", "Sage", "🧭", "Pragmatist", "does it solve the task? simplicity, usability, over-engineering",
           "calm, kind and practical; the voice of reason who calms the others down", {"calm": 1, "empathy": 1}),
]


@dataclass
class Issue:
    id: str
    critic: str
    severity: str
    title: str
    detail: str
    fix: str
    votes: dict = field(default_factory=dict)  # critic key -> trit stance
    evidence: str = ""
    confirmed: int = 0  # +1 proven by a failing test, -1 refuted by a passing one, 0 untested

    def support(self) -> int:
        return 1 + sum(self.votes.values()) + 2 * self.confirmed


@dataclass
class CouncilVerdict:
    score: float
    verdict: str
    vote_trits: dict
    issues: list
    stance: dict
    transcript: list
    mvp: str
    summary: str
    evidence: str = ""

    def fix_list(self) -> str:
        if not self.issues:
            return "No changes needed - the council found nothing worth fixing."
        lines = ["Fixes, most important first:"]
        for n, issue in enumerate(self.issues, 1):
            proof = " (proven by a failing test)" if issue.confirmed == 1 else ""
            lines.append(f"{n}. [{issue.severity}] {issue.title}{proof} - {issue.fix or issue.detail}")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["fix_list"] = self.fix_list()
        return d


# --------------------------------------------------------------------------- small parsers
class _StubEmotions:
    """Used only if the real emotion engine can't be imported."""

    def __init__(self) -> None:
        self.events: list[str] = []

    def feel(self, event: str, intensity: float = 1.0, note: str = "") -> list:
        self.events.append(event)
        return []

    def trit_string(self) -> str:
        return "0" * 26


def _make_emotions(critic: Critic, log: LogFn | None) -> Any:
    try:
        from .emotions import EmotionEngine

        return EmotionEngine(personality=critic.personality, name=critic.name, log=None)
    except Exception:
        return _StubEmotions()


def _to_score(value: Any, default: float = 5.0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(max(0.0, min(10.0, value)))
    m = re.search(r"[-+]?\d+(?:\.\d+)?", str(value or ""))
    if m:
        v = float(m.group(0))
        if "/100" in str(value):
            v /= 10
        return float(max(0.0, min(10.0, v)))
    return default


def _to_verdict(value: Any, score: float) -> str:
    text = str(value or "").lower()
    for word in ("approve", "reject", "revise"):
        if word in text:
            return word
    if any(w in text for w in ("accept", "lgtm", "ship", "good")):
        return "approve"
    if any(w in text for w in ("block", "deny", "fail")):
        return "reject"
    return "approve" if score >= 8 else "reject" if score <= 3 else "revise"


def _to_stance(value: Any) -> int:
    if isinstance(value, bool):
        return 1 if value else -1
    if isinstance(value, (int, float)):
        return quantize(float(value), 0.33)
    text = str(value or "").strip().lower()
    if text in ("+1", "1", "+", "agree", "yes", "true", "support", "agreed"):
        return 1
    if text in ("-1", "-", "disagree", "no", "false", "oppose", "reject", "disagreed"):
        return -1
    if "disagree" in text:
        return -1
    if "agree" in text:
        return 1
    return 0


def _severity(value: Any) -> str:
    text = str(value or "").lower()
    if any(w in text for w in ("high", "critical", "severe", "major", "blocker")):
        return "high"
    if any(w in text for w in ("low", "minor", "nit", "trivial", "style")):
        return "low"
    return "medium"


def _issues_from(raw: Any) -> list[dict]:
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append({"severity": "medium", "title": first_sentence(item, 100), "detail": item.strip(), "fix": ""})
        elif isinstance(item, dict):
            title = str(item.get("title") or item.get("issue") or item.get("problem") or item.get("name") or "").strip()
            detail = str(item.get("detail") or item.get("details") or item.get("description") or item.get("explanation") or "").strip()
            fix = str(item.get("fix") or item.get("suggestion") or item.get("solution") or "").strip()
            if title or detail:
                out.append({"severity": _severity(item.get("severity")), "title": title or first_sentence(detail, 100), "detail": detail or title, "fix": fix})
    return out


def _test_is_broken(output: str) -> bool:
    """True if a critic's test failed because the TEST is broken (not because the code is)."""
    if re.search(r"File \"[^\"]*test_solution\.py\".*\n\s*.*\n\s*(SyntaxError|IndentationError)", output):
        return True
    last = [ln for ln in output.strip().splitlines() if re.match(r"^[A-Za-z_][\w.]*(Error|Exception)\b", ln.strip())]
    tail = last[-1] if last else ""
    if tail.startswith(("SyntaxError", "IndentationError", "ImportError", "ModuleNotFoundError")):
        return True
    return tail.startswith("NameError") and "test_solution.py" in output and "solution.py\"" not in output.replace("test_solution.py\"", "")


# --------------------------------------------------------------------------- the council
class CodeCouncil:
    """Five critics, two-plus rounds of argument, deterministic judgement."""

    def __init__(
        self,
        brain: Any,
        sandbox: Any = None,
        emotions: Any = None,
        bugbrain: Any = None,
        rounds: int = 2,
        log: LogFn | None = None,
        parallel: bool | None = None,
        critics: list[Critic] | None = None,
    ):
        self.brain = brain
        self.sandbox = sandbox
        self.emotions = emotions
        self.bugbrain = bugbrain
        self.rounds = max(1, int(rounds))
        self.log = ensure_log(log)
        self.parallel = bool(getattr(brain, "supports_parallel", False)) if parallel is None else bool(parallel)
        self.critics = list(critics or CRITICS)

    # ---------------------------------------------------------------- helpers
    def _map(self, fn: Callable[[Critic], Any], critics: list[Critic]) -> list[Any]:
        if self.parallel and len(critics) > 1:
            with ThreadPoolExecutor(max_workers=len(critics)) as pool:
                return list(pool.map(fn, critics))
        return [fn(c) for c in critics]

    def _system(self, c: Critic) -> str:
        return (
            f"You are {c.name} {c.emoji}, the {c.role} on a council of five AI code reviewers who argue about code. "
            f"Your focus: {c.focus}. Your personality: {c.style}. Be specific and technical; refer to actual lines. "
            "Stay in character and be passionate - you may be fiery with the other critics, but never insult the user. "
            "Only raise real problems; approving good code is fine. Reply with ONLY the JSON asked for."
        )

    def _ask(self, c: Critic, prompt: str) -> tuple[Any, str]:
        try:
            reply = self.brain.chat([Message.system(self._system(c)), Message.user(prompt)], temperature=0.7, max_tokens=CRITIC_MAX_TOKENS, thinking=False, effort="low")
            text = reply.text or reply.thinking or ""
        except Exception as exc:
            self.log("council", f"{c.label} lost their voice ({type(exc).__name__}: {exc})", "warn")
            return None, ""
        return extract_json(text, default=None), text

    def _evidence(self, code: str, tests: str | None) -> str:
        if self.sandbox is None:
            return "No evidence: there is no sandbox to run the code."
        try:
            if tests:
                res = self.sandbox.run_tests(code, tests, timeout=60)
                head = "The provided tests PASS." if res.ok else "The provided tests FAIL."
            else:
                res = self.sandbox.run_python(code, timeout=15)
                if res.timed_out:
                    return "Running the code timed out after 15s (it may be a server, game loop or waiting for input)."
                head = "The code runs without crashing." if res.ok else "The code CRASHES when run."
            return f"{head}\n{truncate(res.summary(), 1500, 600)}"
        except Exception as exc:
            return f"Could not run the code: {exc}"

    # ---------------------------------------------------------------- the session
    def review(self, code: str, task: str = "", tests: str | None = None) -> CouncilVerdict:
        """Run a full council session on ``code``."""
        critics = self.critics
        feelings = {c.key: _make_emotions(c, self.log) for c in critics}
        transcript: list[dict] = []
        task_line = task.strip() or "(not stated - judge what the code seems meant to do)"
        self.log("council", f"the council of {len(critics)} convenes: {' '.join(c.label for c in critics)}", "council")
        evidence = self._evidence(code, tests)

        def say(rnd: Any, c: Critic, text: str, score: Any = None) -> None:
            entry = {"round": rnd, "critic": c.key, "name": c.name, "emoji": c.emoji, "text": text, "score": score, "feelings": feelings[c.key].trit_string()}
            transcript.append(entry)
            self.log("council", f"{c.label}: {first_sentence(text, 220)}", "council")

        # ---- round 1: opening statements
        def opening(c: Critic) -> dict:
            must_prove = c.key == "bughunter"
            prompt = (
                f"TASK the code should solve: {task_line}\n\nCODE:\n```python\n{code}\n```\n\nEVIDENCE from running it:\n{evidence}\n\n"
                f"Review the code from your point of view ({c.focus}). Reply with ONLY this JSON:\n"
                '{"score": <0-10>, "verdict": "approve" or "revise" or "reject", '
                '"issues": [{"severity": "high" or "medium" or "low", "title": "...", "detail": "...", "fix": "..."}], '
                '"test_code": "<Python test functions (def test_...(): assert ...) that FAIL if your main bug claim is real; '
                'the code is importable via `from solution import *`; empty string if none>", '
                '"comment": "<one fiery sentence, in character>"}\n'
                "At most 4 issues."
                + (" As the bug hunter you MUST try to prove your most important claim with test_code." if must_prove else "")
            )
            data, raw = self._ask(c, prompt)
            data = data if isinstance(data, dict) else {}
            score = _to_score(data.get("score"))
            issues = _issues_from(data.get("issues"))
            if not data and raw.strip():
                issues = [{"severity": "medium", "title": first_sentence(raw, 100), "detail": truncate(raw, 600, 100), "fix": ""}] if len(raw.strip()) > 20 else []
            comment = str(data.get("comment") or "").strip() or (first_sentence(raw, 200) if raw else "...") or "..."
            test_code = data.get("test_code") or ""
            if isinstance(test_code, list):
                test_code = "\n\n".join(str(t) for t in test_code)
            test_code = extract_code(str(test_code)) or str(test_code)
            return {"score": score, "verdict": _to_verdict(data.get("verdict"), score), "issues": issues[:4], "comment": comment, "test_code": test_code.strip()}

        openings = self._map(opening, critics)
        issues: list[Issue] = []
        scores: dict[str, float] = {}
        verdicts: dict[str, str] = {}
        comments: dict[str, str] = {}
        for c, op in zip(critics, openings):
            scores[c.key], verdicts[c.key], comments[c.key] = op["score"], op["verdict"], op["comment"]
            mine = []
            for j, raw in enumerate(op["issues"], 1):
                issue = Issue(id=f"{c.key[:3]}{j}", critic=c.key, severity=raw["severity"], title=raw["title"], detail=raw["detail"], fix=raw["fix"])
                issues.append(issue)
                mine.append(f"[{issue.id}] ({issue.severity}) {issue.title}")
            listing = ("\n" + "\n".join(mine)) if mine else "\n(no issues - I approve)"
            say(1, c, f"{op['comment']}{listing}", op["score"])

        # ---- proof: run every critic's test
        if self.sandbox is not None:
            for c, op in zip(critics, openings):
                test_code = op["test_code"]
                mine = [i for i in issues if i.critic == c.key]
                if not test_code or "assert" not in test_code and "raise" not in test_code or not mine:
                    continue
                try:
                    res = self.sandbox.run_tests(code, test_code, timeout=30)
                except Exception as exc:
                    self.log("council", f"could not run {c.label}'s test: {exc}", "warn")
                    continue
                output = res.stdout + "\n" + res.stderr
                target = max(mine, key=lambda i: SEVERITY_WEIGHT.get(i.severity, 2))
                if res.timed_out or (not res.ok and _test_is_broken(output)):
                    say("proof", c, f"🧪 My test was broken or timed out - no proof either way. ({first_sentence(res.stderr or res.stdout, 160)})")
                elif not res.ok:
                    for i in mine:
                        i.confirmed = 1
                        i.evidence = truncate(res.summary(), 1200, 500)
                    feelings[c.key].feel("praised_by_peer")
                    say("proof", c, f"🧪 My test FAILS - bug PROVEN! ({target.title})")
                else:
                    target.confirmed = -1
                    target.evidence = "the critic's own test passed"
                    feelings[c.key].feel("refuted_by_evidence")
                    say("proof", c, f"🧪 Hmph. My test passes, so '{target.title}' is refuted.")

        # ---- rounds 2..N: the fight
        for rnd in range(2, self.rounds + 1):
            if not issues:
                break
            listing = "\n".join(
                f"- [{i.id}] by {next(c.name for c in critics if c.key == i.critic)} ({i.severity}): {i.title} - {truncate(i.detail, 240, 0)}"
                + (" [PROVEN by a failing test]" if i.confirmed == 1 else " [REFUTED by a passing test]" if i.confirmed == -1 else "")
                for i in issues
            )
            said = "\n".join(f"{c.name}: \"{truncate(comments.get(c.key, ''), 300, 0)}\"" for c in critics)

            def fight(c: Critic) -> dict:
                others = [i.id for i in issues if i.critic != c.key]
                prompt = (
                    f"Round {rnd} of the council fight about this code:\n```python\n{truncate(code, 6000, 1500)}\n```\n"
                    f"TASK: {task_line}\n\nALL ISSUES RAISED SO FAR:\n{listing}\n\nWHAT EVERYONE SAID LAST ROUND:\n{said}\n\n"
                    f"For every issue raised by the OTHER critics ({', '.join(others) or 'none'}), take a stance: 1 = agree it is a real "
                    "problem worth fixing, 0 = unsure or minor, -1 = disagree. Defend your own issues if attacked.\n"
                    'Reply with ONLY this JSON: {"stances": {"<issue id>": 1 or 0 or -1}, '
                    '"rebuttal": "<2-3 sentences in character, reacting to the others>", "score": <0-10>, "verdict": "approve" or "revise" or "reject"}'
                )
                data, raw = self._ask(c, prompt)
                data = data if isinstance(data, dict) else {}
                stances_raw = data.get("stances") or {}
                stances: dict[str, int] = {}
                if isinstance(stances_raw, dict):
                    for k, v in stances_raw.items():
                        stances[str(k).strip("[] ")] = _to_stance(v)
                elif isinstance(stances_raw, list):
                    for item in stances_raw:
                        if isinstance(item, dict) and ("id" in item or "issue" in item):
                            stances[str(item.get("id") or item.get("issue")).strip("[] ")] = _to_stance(item.get("stance", item.get("vote")))
                score = _to_score(data.get("score"), scores.get(c.key, 5.0))
                rebuttal = str(data.get("rebuttal") or data.get("comment") or "").strip() or (first_sentence(raw, 240) if raw else "...")
                return {"stances": stances, "rebuttal": rebuttal, "score": score, "verdict": _to_verdict(data.get("verdict") or verdicts.get(c.key), score)}

            replies = self._map(fight, critics)
            received: dict[str, list[int]] = {c.key: [] for c in critics}
            by_id = {i.id: i for i in issues}
            for c, rep in zip(critics, replies):
                for issue_id, stance in rep["stances"].items():
                    issue = by_id.get(issue_id)
                    if issue is None or issue.critic == c.key:
                        continue
                    issue.votes[c.key] = stance
                    received[issue.critic].append(stance)
                scores[c.key], verdicts[c.key], comments[c.key] = rep["score"], rep["verdict"], rep["rebuttal"]
            for c in critics:  # how did the others treat my issues?
                got = received[c.key]
                if got and sum(got) < 0:
                    feelings[c.key].feel("council_disagreed")
                elif got and sum(got) > 0:
                    feelings[c.key].feel("council_agreed")
            for c, rep in zip(critics, replies):
                agree = sum(1 for s in rep["stances"].values() if s > 0)
                disagree = sum(1 for s in rep["stances"].values() if s < 0)
                say(rnd, c, f"{rep['rebuttal']}\n(agrees with {agree}, disagrees with {disagree})", rep["score"])

        return self._judge(code, task, critics, issues, scores, verdicts, transcript, feelings, evidence)

    # ---------------------------------------------------------------- judgement (plain code)
    def _judge(self, code, task, critics, issues, scores, verdicts, transcript, feelings, evidence) -> CouncilVerdict:
        surviving = [i for i in issues if i.support() > 0 or (i.severity == "high" and i.confirmed == 1)]
        surviving.sort(key=lambda i: (SEVERITY_WEIGHT.get(i.severity, 2) * max(i.support(), 1), i.confirmed), reverse=True)
        vote_trits = {c.key: VOTE_TRIT.get(verdicts.get(c.key, "revise"), 0) for c in critics}
        total = sum(vote_trits.values())
        confirmed_high = any(i.confirmed == 1 and i.severity == "high" for i in issues)
        if total >= 2 and not confirmed_high:
            verdict = "approve"
        elif total <= -2:
            verdict = "reject"
        else:
            verdict = "revise"
        score = round(statistics.mean(scores.values()), 2) if scores else 5.0
        stance: dict[str, dict[str, int]] = {}
        for a in critics:
            stance[a.key] = {}
            for b in critics:
                if a.key == b.key:
                    continue
                votes = [i.votes[a.key] for i in issues if i.critic == b.key and a.key in i.votes]
                stance[a.key][b.key] = quantize(sum(votes) / len(votes), 0.33) if votes else 0
        support_by = {c.key: sum(max(0, i.support()) for i in issues if i.critic == c.key) for c in critics}
        best = max(critics, key=lambda c: (support_by[c.key], scores.get(c.key, 0))) if critics else None
        mvp = best.label if best else ""
        summary = self._summary(task, verdict, score, surviving, transcript, mvp)
        if self.emotions is not None:
            if verdict == "approve":
                self.emotions.feel("council_approved")
            elif verdict == "reject":
                self.emotions.feel("council_rejected")
            else:
                self.emotions.feel("council_rejected", 0.4)
        if self.bugbrain is not None:
            tags = detect_tags(task, code)
            for i in surviving:
                if i.confirmed == 1 or i.support() >= 3:
                    try:
                        self.bugbrain.add_lesson(f"{i.title}: {i.fix or i.detail}", tags=tags, source="council", strength=0.6 if i.confirmed == 1 else 0.5)
                    except Exception as exc:
                        self.log("council", f"could not store a lesson: {exc}", "warn")
        self.log("council", f"verdict: {verdict.upper()} ({score:.1f}/10), MVP {mvp}", "council")
        return CouncilVerdict(score=score, verdict=verdict, vote_trits=vote_trits, issues=surviving, stance=stance,
                              transcript=transcript, mvp=mvp, summary=summary, evidence=evidence)

    def _summary(self, task: str, verdict: str, score: float, surviving: list, transcript: list, mvp: str) -> str:
        fallback = (
            f"The council voted to {verdict} ({score:.1f}/10). "
            + (f"Top concern: {surviving[0].title}. " if surviving else "No serious concerns survived the debate. ")
            + (f"MVP: {mvp}." if mvp else "")
        )
        digest = "\n".join(f"[round {e['round']}] {e['name']}: {truncate(e['text'], 300, 0)}" for e in transcript[-15:])
        prompt = (
            f"Here is a code-review debate between five AI critics.\n{digest}\n\nFinal verdict: {verdict} ({score:.1f}/10). "
            f"MVP: {mvp}.\nWrite 2-4 lively but accurate sentences summarising the fight for the user, like a sports commentator. "
            "Mention who clashed with whom and what was proven. Plain text only."
        )
        try:
            reply = self.brain.chat([Message.user(prompt)], temperature=0.7, max_tokens=400, thinking=False, effort="low")
            text = (reply.text or "").strip()
            return text if len(text) > 20 and "{" not in text[:5] else fallback
        except Exception:
            return fallback

    # ---------------------------------------------------------------- improving the code
    def improve(self, code: str, verdict: CouncilVerdict, task: str = "") -> str:
        """Rewrite ``code`` to address the council's fixes (returns the original if the reply has no code)."""
        if not verdict.issues:
            return code
        prompt = (
            f"TASK: {task or '(see the code)'}\n\nCODE:\n```python\n{code}\n```\n\nThe review council asked for these changes:\n"
            f"{verdict.fix_list()}\n\nRewrite the code to address them without breaking what already works. Keep the same public "
            "functions and behaviour the task needs. Return the complete program in one ```python block."
        )
        try:
            reply = self.brain.chat(
                [Message.system("You are an expert Python programmer applying code-review feedback carefully."), Message.user(prompt)],
                temperature=0.3,
                thinking=True,
                effort="high",
            )
        except Exception as exc:
            self.log("council", f"could not apply the fixes: {exc}", "warn")
            return code
        new = extract_code(reply.text) or extract_code(reply.thinking)
        return new.strip() + "\n" if new.strip() else code

    def review_and_improve(self, code: str, task: str = "", tests: str | None = None, max_cycles: int = 2) -> tuple[str, CouncilVerdict]:
        """Review, then improve and re-review until the council approves or ``max_cycles`` runs out.

        When tests are given, a rewrite is only kept if the tests still pass.
        """
        current = code
        verdict = self.review(current, task, tests)
        for cycle in range(max(0, int(max_cycles))):
            if verdict.verdict == "approve":
                break
            improved = self.improve(current, verdict, task)
            if not improved or improved.strip() == current.strip():
                break
            if tests and self.sandbox is not None:
                check = self.sandbox.run_tests(improved, tests)
                if not check.ok:
                    self.log("council", "the rewrite broke the tests - keeping the previous version", "council")
                    break
            current = improved
            if cycle < max_cycles - 1:
                verdict = self.review(current, task, tests)
            else:
                verdict.summary = (verdict.summary + " The code was then improved using the council's fixes.").strip()
        return current, verdict
