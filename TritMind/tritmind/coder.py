"""The coding loop: recall -> plan -> tests -> code -> pre-flight -> run -> debug -> learn.

This is where TritMind's learning shows up most. Before writing code it recalls
the lessons from past bugs on *similar kinds of projects* (Flask apps, games,
data scripts...) and puts them in the prompt. Before running the code it scans it
for bug patterns it has seen before and fixes them first. When a test fails it
reads the error, reflects on the root cause, fixes the code, and - once the fix
works - writes a new lesson so the same bug doesn't happen next time.

The coder needs a TritMind-like ``agent`` with: brain, sandbox, bugbrain,
emotions, thinker, council, memory, gut, config, log. Any of bugbrain, emotions,
thinker, council, memory and gut may be ``None``.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, fields
from typing import Any

from .brains.base import Message
from .memory import detect_tags
from .textutil import extract_code, first_sentence, truncate

ENTRYPOINT_RULE = (
    "Put any program entry point (game loop, web server start, input() prompts, plt.show(), endless loops) under "
    "`if __name__ == \"__main__\":` so the module can be imported by tests without side effects."
)

CODER_SYSTEM = (
    "You are an expert, careful Python programmer. You write clean, correct, well-named code with docstrings, "
    "handle edge cases and errors, and use only the standard library unless the task needs a package. "
    + ENTRYPOINT_RULE
    + " Reply with the COMPLETE program in a single ```python code block."
)

TEST_SYSTEM = (
    "You write precise pytest-style tests. Tests are plain functions named test_* using assert. The solution lives in "
    "module `solution` and is already imported with `from solution import *`. Never use input(), the network, GUIs, "
    "sleeps or randomness without a seed. Test the behaviour the task asks for - not implementation details. "
    "Reply with ONLY a ```python code block."
)

RIGOR_HINT = {
    0: "Write 2-3 simple tests of the main behaviour.",
    1: "Write 4-6 tests: the main behaviour plus the obvious edge cases (empty input, zero, negative numbers...).",
    2: "Write 6-10 thorough tests: main behaviour, every edge case you can think of, and error handling.",
}


@dataclass
class CodeResult:
    """Everything that happened while solving one coding task."""

    task: str
    code: str
    tests: str
    passed: bool
    attempts: int
    output: str
    plan: str
    lessons_used: list = field(default_factory=list)
    lessons_learned: list = field(default_factory=list)
    warnings_prevented: list = field(default_factory=list)
    verdict: Any = None
    log: list = field(default_factory=list)
    feelings: str = ""
    tags: list = field(default_factory=list)
    gut_risk: float | None = None
    seconds: float = 0.0

    def report(self) -> str:
        status = "✅ passed" if self.passed else "❌ not passing yet"
        lines = [
            f"### {status} after {self.attempts} attempt(s) ({self.seconds:.0f}s)",
            f"**Task:** {first_sentence(self.task, 300)}",
            f"**Project tags:** {', '.join(self.tags) or '-'}",
        ]
        if self.lessons_used:
            lines.append(f"**Past lessons recalled:** {len(self.lessons_used)}")
        if self.warnings_prevented:
            lines.append("**Bugs prevented before running (from memory):**\n" + "\n".join(f"- {w}" for w in self.warnings_prevented))
        if self.lessons_learned:
            lines.append(f"**New lessons learned:** {len(self.lessons_learned)}")
        if self.gut_risk is not None:
            lines.append(f"**Gut feeling (TritNet risk):** {self.gut_risk:.0%}")
        if self.verdict is not None:
            lines.append(f"**Council verdict:** {getattr(self.verdict, 'verdict', '?')} (score {getattr(self.verdict, 'score', 0):.1f}/10)")
        if self.feelings:
            lines.append(f"**Feelings now:** {self.feelings}")
        lines.append("\n```python\n" + self.code + "\n```")
        if not self.passed:
            lines.append("**Last output:**\n```\n" + truncate(self.output, 1500, 600) + "\n```")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        d = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "verdict"}
        v = self.verdict
        d["verdict"] = v.to_dict() if hasattr(v, "to_dict") else (None if v is None else str(v))
        return d


class Coder:
    """Solves coding tasks with tests, debugging and learning."""

    def __init__(self, agent: Any):
        self.agent = agent

    # ---------------------------------------------------------------- helpers
    @property
    def log(self):
        return self.agent.log

    def _emotions(self):
        return getattr(self.agent, "emotions", None)

    def _temperature(self) -> float:
        base = float(getattr(self.agent.config, "temperature", 0.6))
        emo = self._emotions()
        delta = emo.behavior().temperature_delta if emo else 0.0
        return max(0.0, min(1.2, base + delta))

    def _ask_code(self, prompt: str, *, thinking: bool, fallback: str = "") -> str:
        reply = self.agent.brain.chat(
            [Message.system(CODER_SYSTEM), Message.user(prompt)],
            temperature=self._temperature(),
            thinking=thinking,
            effort="high" if thinking else "medium",
        )
        code = extract_code(reply.text) or extract_code(reply.thinking)
        return code.strip() or fallback

    # ---------------------------------------------------------------- the steps
    def write_tests(self, task: str, plan: str = "", rigor: int = 1) -> str:
        prompt = (
            f"TASK:\n{task}\n\n" + (f"PLAN:\n{plan}\n\n" if plan else "") + RIGOR_HINT.get(rigor, RIGOR_HINT[1]) + "\n"
            "If the task is a program that cannot be unit-tested (a game, a GUI, a web server), test its helper "
            "functions, or just check that the module imports and defines what the task asks for."
        )
        reply = self.agent.brain.chat([Message.system(TEST_SYSTEM), Message.user(prompt)], temperature=0.2, thinking=False)
        tests = extract_code(reply.text)
        if not tests or "assert" not in tests and "def test" not in tests:
            tests = "def test_module_imports():\n    import solution  # the program at least loads without crashing\n"
        return tests.strip() + "\n"

    def write_code(self, task: str, plan: str, context: str, tests: str, thinking: bool) -> str:
        prompt = (
            f"TASK:\n{task}\n\n"
            + (f"PLAN:\n{plan}\n\n" if plan else "")
            + (f"{context}\n\n" if context else "")
            + f"Your code must pass these tests (the tests import it as `solution`):\n```python\n{tests}\n```\n"
            "Write the complete solution."
        )
        return self._ask_code(prompt, thinking=thinking)

    def fix_warnings(self, task: str, code: str, warnings: list, tests: str) -> str:
        listed = "\n".join(f"- line {w.line or '?'}: {w.message}" for w in warnings)
        prompt = (
            f"TASK:\n{task}\n\nCODE:\n```python\n{code}\n```\n\n"
            f"Before running this, your memory of past bugs flagged these patterns:\n{listed}\n\n"
            "Fix each one that is a real problem (keep the behaviour the task asks for). If a warning is a false alarm, "
            "leave that part alone. Return the complete corrected program."
        )
        return self._ask_code(prompt, thinking=False, fallback=code)

    def fix_code(self, task: str, code: str, tests: str, output: str, reflection: str, context: str) -> str:
        prompt = (
            f"TASK:\n{task}\n\nCURRENT CODE (it FAILED):\n```python\n{code}\n```\n\n"
            f"TESTS:\n```python\n{tests}\n```\n\nERROR OUTPUT:\n```\n{truncate(output, 3500, 1500)}\n```\n\n"
            + (f"ROOT-CAUSE ANALYSIS:\n{reflection}\n\n" if reflection else "")
            + (f"{context}\n\n" if context else "")
            + "Fix the bug(s). Return the complete corrected program."
        )
        return self._ask_code(prompt, thinking=True, fallback=code)

    def judge_tests(self, task: str, code: str, tests: str, output: str) -> dict:
        prompt = (
            f"TASK:\n{task}\n\nCODE:\n```python\n{code}\n```\n\nTESTS:\n```python\n{tests}\n```\n\n"
            f"The same failure keeps happening:\n```\n{truncate(output, 2500, 1000)}\n```\n"
            'Is the CODE wrong or are the TESTS wrong (expecting something the task never asked for, or a wrong value)? '
            'Answer JSON: {"wrong": "code" or "tests", "reason": "<one sentence>"}'
        )
        verdict = self.agent.brain.ask_json(prompt, default={}, temperature=0.1)
        return verdict if isinstance(verdict, dict) else {}

    def fix_tests(self, task: str, tests: str, reason: str) -> str:
        prompt = (
            f"TASK:\n{task}\n\nThese tests have a mistake ({reason}):\n```python\n{tests}\n```\n"
            "Rewrite them so they correctly test what the task asks. Keep every correct test."
        )
        reply = self.agent.brain.chat([Message.system(TEST_SYSTEM), Message.user(prompt)], temperature=0.2)
        return (extract_code(reply.text) or tests).strip() + "\n"

    # ---------------------------------------------------------------- main loop
    def solve(
        self,
        task: str,
        tests: str | None = None,
        *,
        council: bool | None = None,
        max_attempts: int | None = None,
        think_depth: int | None = None,
    ) -> CodeResult:
        a = self.agent
        cfg = a.config
        emo = self._emotions()
        bug = getattr(a, "bugbrain", None)
        memory = getattr(a, "memory", None)
        thinker = getattr(a, "thinker", None)
        started = time.time()
        trace: list[dict] = []

        def step(text: str, kind: str = "code") -> None:
            trace.append({"t": round(time.time() - started, 2), "kind": kind, "text": text})
            self.log("coder", text, kind)

        if emo:
            emo.feel("task_started")
        behavior = emo.behavior() if emo else None
        tags = detect_tags(task)
        step(f"new task (project type: {', '.join(t for t in tags if not t.startswith('lib:')) or 'general'})")

        # 1. recall lessons from past bugs and related knowledge
        lessons = bug.lessons_for(task, tags=tags) if bug else []
        lessons_block = bug.lessons_prompt(lessons) if bug else ""
        if lessons:
            learned_n = sum(1 for l in lessons if l.source != "innate")
            innate_n = len(lessons) - learned_n
            parts = [f"{learned_n} from my own past bugs" if learned_n else "", f"{innate_n} built-in Python pitfall(s)" if innate_n else ""]
            step(f"recalled {len(lessons)} lesson(s): {' + '.join(p for p in parts if p)}", "learn")
        knowledge = []
        if memory is not None:
            knowledge = [item for item, _ in memory.search(task, kind=["knowledge", "skill"], tags=tags, k=3)]
        knowledge_block = ""
        if knowledge:
            knowledge_block = "THINGS YOU LEARNED BEFORE THAT MAY HELP:\n" + "\n".join(f"- {first_sentence(i.text, 300)}" for i in knowledge)
        context = "\n\n".join(x for x in (lessons_block, knowledge_block) if x)

        # 2. plan (deeper when the emotions say so)
        depth = think_depth if think_depth is not None else cfg.thinking_depth + (behavior.thinking_depth_delta if behavior else 0)
        depth = max(0, min(3, depth))
        plan = ""
        if thinker is not None:
            try:
                plan = thinker.plan(task, context=context)
                step("made a plan", "think")
            except Exception as exc:  # planning is a nice-to-have
                step(f"planning skipped ({exc})", "warn")

        # 3. tests
        generated_tests = not tests
        if generated_tests:
            rigor = behavior.test_rigor if behavior else 1
            tests = self.write_tests(task, plan, rigor=rigor)
            step(f"wrote tests (rigor {rigor})", "test")

        # 4. code
        code = self.write_code(task, plan, context, tests, thinking=depth >= 1)
        if not code:
            code = "# (the model returned no code)\n"
        step(f"wrote {len(code.splitlines())} lines of code")

        # 5. pre-flight: catch known bug patterns BEFORE running
        warnings_prevented: list[str] = []
        if bug:
            serious = [w for w in bug.preflight(code, tags) if w.severity in ("high", "medium")]
            if serious:
                step(f"pre-flight: {len(serious)} known bug pattern(s) spotted - fixing them before running", "learn")
                fixed = self.fix_warnings(task, code, serious, tests)
                if fixed and fixed.strip() != code.strip():
                    still = {(w.lesson_id, w.message) for w in bug.preflight(fixed, tags)}
                    gone = [w for w in serious if (w.lesson_id, w.message) not in still]
                    warnings_prevented = [w.message for w in gone]
                    code = fixed
                    real_ids = [w.lesson_id for w in gone if w.lesson_id and not str(w.lesson_id).startswith("innate:")]
                    if real_ids:
                        bug.reinforce(sorted(set(real_ids)), success=True)

        # 6. gut feeling from the from-scratch ternary network
        gut_risk = None
        gut = a.trained_gut() if hasattr(a, "trained_gut") else getattr(a, "gut", None)
        if gut is not None:
            try:
                gut_risk = gut.predict_risk(code)
            except Exception:
                gut_risk = None
            if gut_risk is not None:
                if gut_risk > 0.7:
                    step(f"gut feeling: this code looks risky ({gut_risk:.0%}) - thinking harder", "gut")
                    if emo:
                        emo.feel("gut_risk_high")
                    depth = min(3, depth + 1)
                elif gut_risk < 0.3 and emo:
                    emo.feel("gut_risk_low", 0.5)

        # 7. run -> debug loop
        max_attempts = max_attempts or cfg.max_fix_attempts
        attempts, passed, output = 0, False, ""
        failures: dict[str, str] = {}  # signature -> latest case id
        last_signature, repeats, tests_fixed = None, 0, False
        while attempts < max_attempts:
            attempts += 1
            result = a.sandbox.run_tests(code, tests)
            output = result.summary()
            if result.ok:
                passed = True
                step(f"all tests pass (attempt {attempts})", "success")
                if emo:
                    emo.feel("test_passed")
                break
            error = None
            if bug:
                from .learning import parse_error

                error = parse_error(result.stderr + "\n" + result.stdout, code)
            short = error.short() if error else first_sentence(result.stderr or result.stdout or "failed", 160)
            step(f"attempt {attempts} failed: {short}", "error")
            if bug and error:
                info = bug.observe_failure(task, code, error, tags)
                failures[info.get("signature") or error.signature] = info.get("case_id")
                if info.get("repeat") and info.get("lesson") is not None:
                    step(f"I've made this exact bug before: {info['lesson'].text}", "emotion")
            elif emo:
                emo.feel("test_failed")
            signature = error.signature if error else short
            repeats = repeats + 1 if signature == last_signature else 1
            last_signature = signature
            if attempts >= max_attempts:
                break
            if repeats >= 2 and generated_tests and not tests_fixed:
                judgement = self.judge_tests(task, code, tests, output)
                if str(judgement.get("wrong", "")).lower().startswith("test"):
                    step(f"the tests themselves look wrong ({judgement.get('reason', '')}) - fixing the tests", "test")
                    tests = self.fix_tests(task, tests, str(judgement.get("reason", "")))
                    tests_fixed = True
                    continue
            reflection = ""
            if thinker is not None:
                try:
                    reflection = thinker.reflect_on_error(task, code, output, lessons=lessons_block)
                except Exception:
                    reflection = ""
            code = self.fix_code(task, code, tests, output, reflection, context)
            step("applied a fix")
            if emo:
                emo.tick()

        # 8. learn from what happened
        learned: list[str] = []
        if bug and passed and failures:
            for case_id in failures.values():
                if not case_id:
                    continue
                lesson = bug.observe_fix(case_id, code)
                if lesson is not None:
                    learned.append(lesson.id)
                    step(f"learned: {lesson.text}", "learn")
        if bug and lessons and passed and attempts == 1:
            # Credit only lessons that plausibly mattered: ones learned from real experience, or built-in
            # ones about this same kind of project. (A generic tip in the prompt didn't "prevent" anything.)
            project = {t for t in tags if not t.startswith("lib:") and t != "python"}
            helped = [l.id for l in lessons if l.source != "innate" or (project & set(l.tags))]
            if helped:
                bug.reinforce(helped, success=True)
        if emo and not passed and attempts >= 3:
            emo.feel("many_failures")

        # 9. the council reviews working code
        verdict = None
        use_council = cfg.use_council if council is None else council
        council_obj = getattr(a, "council", None)
        if passed and use_council and council_obj is not None:
            step("asking the council of five critics to review the code", "council")
            try:
                new_code, verdict = council_obj.review_and_improve(code, task=task, tests=tests, max_cycles=1)
                if new_code and new_code.strip() != code.strip():
                    check = a.sandbox.run_tests(new_code, tests)
                    if check.ok:
                        code = new_code
                        output = check.summary()
                        step("council improvements applied (tests still pass)", "council")
                    else:
                        step("council's rewrite broke the tests - keeping the working version", "council")
            except Exception as exc:
                step(f"council review failed: {exc}", "warn")

        # 10. remember the episode (and the working code as a reusable skill)
        all_tags = sorted(set(tags) | set(detect_tags(code=code)))
        if memory is not None:
            salience = emo.salience() if emo else 0.0
            memory.add(
                "episode",
                f"Task: {first_sentence(task, 200)} -> {'passed' if passed else 'failed'} after {attempts} attempt(s)",
                data={"task": task, "passed": passed, "attempts": attempts, "code": code[:6000], "tests": tests[:3000]},
                tags=all_tags,
                salience=salience,
                dedupe=False,
            )
            if passed:
                memory.add("skill", f"Working solution: {first_sentence(task, 200)}", data={"code": code, "tests": tests}, tags=all_tags, strength=0.6)
        if emo:
            emo.feel("task_complete" if passed else "task_failed")
        return CodeResult(
            task=task,
            code=code,
            tests=tests,
            passed=passed,
            attempts=attempts,
            output=output,
            plan=plan,
            lessons_used=[l.id for l in lessons],
            lessons_learned=learned,
            warnings_prevented=warnings_prevented,
            verdict=verdict,
            log=trace,
            feelings=emo.describe() if emo else "",
            tags=all_tags,
            gut_risk=gut_risk,
            seconds=time.time() - started,
        )
