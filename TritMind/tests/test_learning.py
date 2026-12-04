"""BugBrain: real tracebacks in, lessons out - and the same bug is recognised next time."""
import json

import pytest

from tritmind.brains import ScriptedBrain
from tritmind.learning import AST_RULES, INNATE_LESSONS, BugBrain, ErrorInfo, normalize_message, parse_error
from tritmind.memory import MemoryStore
from tritmind.sandbox import Sandbox


class FakeEmotions:
    def __init__(self):
        self.events = []

    def feel(self, event, intensity=1.0, note=""):
        self.events.append(event)
        return []

    def salience(self):
        return 0.8

    def behavior(self):
        return type("B", (), {"consult_memory_more": False})()


@pytest.fixture(scope="module")
def sb(tmp_path_factory):
    return Sandbox(str(tmp_path_factory.mktemp("ws")), timeout=10)


@pytest.mark.parametrize(
    "code, etype",
    [
        ("x = 1\nprint(y)\n", "NameError"),
        ("items = [1, 2]\nprint(items[5])\n", "IndexError"),
        ("d = {}\nprint(d['missing'])\n", "KeyError"),
        ("print('a' + 1)\n", "TypeError"),
        ("print(1 / 0)\n", "ZeroDivisionError"),
        ("def f(:\n    pass\n", "SyntaxError"),
        ("def f():\nreturn 1\n", "IndentationError"),
    ],
)
def test_parse_real_tracebacks(sb, code, etype):
    res = sb.run_python(code)
    err = parse_error(res.stderr, code)
    assert isinstance(err, ErrorInfo) and err.error_type == etype
    assert err.signature.startswith(etype) and err.short()
    if etype not in ("SyntaxError", "IndentationError"):
        assert err.line is not None and err.line_text.strip()


def test_parse_assertion_timeout_and_clean_output(sb):
    res = sb.run_tests("def add(a, b):\n    return a - b\n", "def test_add():\n    assert add(1, 2) == 3\n")
    assert parse_error(res.stderr + res.stdout).error_type == "AssertionError"
    slow = Sandbox(sb.workdir, timeout=1).run_python("import time\ntime.sleep(5)")
    assert parse_error(slow.stderr).error_type == "TimeoutError"
    assert parse_error("all good, 3 passed") is None


def test_same_bug_shares_a_signature():
    a = normalize_message("NameError", "name 'total' is not defined")
    b = normalize_message("NameError", "name 'count' is not defined")
    assert a == b
    assert normalize_message("KeyError", "'apple'") == normalize_message("KeyError", "'pear'")


def test_learning_loop_with_a_brain_and_repeat_detection(sb):
    memory = MemoryStore(None)
    emotions = FakeEmotions()
    lesson_json = json.dumps({"lesson": "Always return 0 for an empty list before dividing by len().",
                              "fix_summary": "guard the empty list",
                              "regex": r"return\s+sum\([^)]*\)\s*/\s*len\("})
    brain = ScriptedBrain(default=f"```json\n{lesson_json}\n```")
    bug = BugBrain(memory, brain=brain, emotions=emotions)
    task = "Write average(numbers) for a list; an empty list returns 0"
    bad = "def average(numbers):\n    return sum(numbers) / len(numbers)\n"
    good = "def average(numbers):\n    if not numbers:\n        return 0\n    return sum(numbers) / len(numbers)\n"
    res = sb.run_tests(bad, "def test_empty():\n    assert average([]) == 0\n")
    err = parse_error(res.stderr + res.stdout, bad)
    first = bug.observe_failure(task, bad, err)
    assert first["repeat"] is False and first["case_id"]
    lesson = bug.observe_fix(first["case_id"], good)
    assert lesson is not None and lesson.text.startswith("Always") and "ZeroDivisionError" in lesson.signature
    assert "bug_fixed" in emotions.events and "lesson_learned" in emotions.events
    # the learned regex flags the bad pattern in NEW code, but not the fixed version
    flagged = bug.preflight("def mean(values):\n    return sum(values) / len(values)\n")
    assert any(w.lesson_id == lesson.id for w in flagged)
    assert not any(w.lesson_id == lesson.id for w in bug.preflight(good))
    # the same bug again (different names) -> recognised, and it makes the AI mad
    again = bug.observe_failure("Write mean(values) for a list", "def mean(values):\n    return sum(values) / len(values)\n", err)
    assert again["repeat"] is True and again["lesson"].id == lesson.id
    assert "same_bug_again" in emotions.events
    # a similar new task gets the lesson in its prompt
    recalled = bug.lessons_for("Write median(numbers) of a list of numbers; empty list returns 0")
    assert any(l.id == lesson.id for l in recalled)
    assert "do not repeat" in bug.lessons_prompt(recalled).lower()
    bug.reinforce([lesson.id], success=True)
    assert bug.get_lesson(lesson.id).times_prevented >= 1 and "lesson_prevented_bug" in emotions.events


def test_template_lesson_without_a_brain(sb):
    bug = BugBrain(MemoryStore(None), brain=None)
    code = "print(totl)\n"
    err = parse_error(sb.run_python(code).stderr, code)
    case = bug.observe_failure("print the total", code, err)
    lesson = bug.observe_fix(case["case_id"], "total = 3\nprint(total)\n")
    assert lesson is not None and lesson.text


def test_static_rules_and_innate_seeding():
    assert {"mutable_default_arg", "bare_except", "modify_list_while_iterating", "is_literal_compare", "eq_none", "shadow_builtin"} <= set(AST_RULES)
    memory = MemoryStore(None)
    bug = BugBrain(memory)
    count = len(memory)
    assert count >= len(INNATE_LESSONS) - 1 and BugBrain(memory).stats()["innate"] == bug.stats()["innate"]
    assert len(memory) == count  # seeding twice adds nothing
    code = "def add(item, bucket=[]):\n    bucket.append(item)\n    try:\n        return bucket\n    except:\n        return None\n"
    messages = " ".join(w.message.lower() for w in bug.preflight(code))
    assert "default" in messages and "except" in messages


def test_lessons_for_prefers_the_same_kind_of_project():
    bug = BugBrain(MemoryStore(None), seed_innate=False)
    flask = bug.add_lesson("Flask views must return a response, never None.", tags=["web-backend", "lib:flask"])
    bug.add_lesson("Pygame needs pygame.init() before creating the window.", tags=["game", "lib:pygame"])
    hits = bug.lessons_for("Make a Flask API with a route that returns a list of users")
    assert hits and hits[0].id == flask.id
