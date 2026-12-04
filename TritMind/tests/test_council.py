import json

from tritmind.brains import ScriptedBrain
from tritmind.council import CRITICS, CodeCouncil, CouncilVerdict, Issue
from tritmind.memory import MemoryStore
from tritmind.sandbox import Sandbox

BUGGY = "def average(numbers):\n    return sum(numbers) / len(numbers)\n"


def opening(score, verdict, issues=(), test_code="", comment="Hmph."):
    return "```json\n" + json.dumps({"score": score, "verdict": verdict, "issues": list(issues), "test_code": test_code, "comment": comment}) + "\n```"


def make_brain(rex_test: str, fight_stance: int = 1):
    rex_issue = {"severity": "high", "title": "Crashes on an empty list", "detail": "len([]) is 0 -> ZeroDivisionError", "fix": "return 0 for []"}
    archie_issue = {"severity": "low", "title": "Missing docstring", "detail": "no docs", "fix": "add a docstring"}
    rules = [
        (r"Round 2 of the council fight", lambda m, t: json.dumps(
            {"stances": {"bug1": fight_stance, "arc1": -1}, "rebuttal": "I stand by it!", "score": 4, "verdict": "revise"})),
        (r"You are Rex", opening(2, "reject", [rex_issue], test_code=rex_test, comment="This code is a crime scene!")),
        (r"You are Archie", opening(6, "revise", [archie_issue], comment="Where are the docs?")),
        (r"You are Blitz", opening(8, "approve", comment="Fast enough, I guess.")),
        (r"You are Vault", opening(7, "approve", comment="No injection here. Suspicious.")),
        (r"You are Sage", opening(7, "revise", comment="Let's be practical.")),
        (r"sports commentator", "Rex proved the crash and everyone piled on."),
        (r"review council asked for these changes", "```python\ndef average(numbers):\n    return sum(numbers) / len(numbers) if numbers else 0\n```"),
    ]
    return ScriptedBrain(rules=rules, default="{}")


class Lessons:
    def __init__(self):
        self.added = []

    def add_lesson(self, text, **kw):
        self.added.append((text, kw))


def test_critics_roster():
    assert [c.key for c in CRITICS] == ["architect", "bughunter", "optimizer", "security", "pragmatist"]
    assert [c.name for c in CRITICS] == ["Archie", "Rex", "Blitz", "Vault", "Sage"]


def test_issue_support_math():
    issue = Issue("x1", "architect", "high", "t", "d", "f", votes={"bughunter": 1, "security": -1, "pragmatist": 1}, confirmed=1)
    assert issue.support() == 1 + 1 + 2


def test_bug_is_proven_by_a_failing_test_and_becomes_a_lesson(tmp_path):
    sandbox = Sandbox(str(tmp_path / "ws"), timeout=30)
    lessons = Lessons()
    council = CodeCouncil(make_brain("def test_empty():\n    assert average([]) == 0\n"), sandbox=sandbox, bugbrain=lessons, rounds=2, parallel=False)
    v = council.review(BUGGY, task="average of a list (empty list returns 0)")
    assert isinstance(v, CouncilVerdict)
    crash = next(i for i in v.issues if i.critic == "bughunter")
    assert crash.confirmed == 1 and "ZeroDivisionError" in crash.evidence
    assert v.verdict == "revise"  # a proven high-severity bug blocks approval
    assert v.issues[0].critic == "bughunter"  # most important first
    assert all(i.critic != "architect" for i in v.issues)  # Archie's docstring nit was voted down
    assert "Rex" in v.mvp
    assert v.stance["optimizer"]["bughunter"] == 1 and v.stance["optimizer"]["architect"] == -1
    assert any(e["round"] == "proof" for e in v.transcript) and any(e["round"] == 2 for e in v.transcript)
    assert v.summary.startswith("Rex proved")
    assert lessons.added and lessons.added[0][1]["source"] == "council"
    assert "1." in v.fix_list()
    assert v.to_dict()["fix_list"]


def test_passing_test_refutes_the_claim(tmp_path):
    sandbox = Sandbox(str(tmp_path / "ws"), timeout=30)
    council = CodeCouncil(make_brain("def test_basic():\n    assert average([2, 4]) == 3\n"), sandbox=sandbox, rounds=1, parallel=False)
    v = council.review(BUGGY)
    refuted = [i for i in v.issues + [] if i.critic == "bughunter"]
    # refuted (-1 => support 1 - 2 = -1) and not confirmed -> dropped from the surviving list
    assert not refuted


def test_garbage_replies_never_crash():
    council = CodeCouncil(ScriptedBrain(default="I refuse to answer in JSON!!"), sandbox=None, rounds=2, parallel=True)
    v = council.review("print('hi')")
    assert v.verdict in ("approve", "revise", "reject") and len(v.transcript) >= 5


def test_review_and_improve_keeps_only_passing_rewrites(tmp_path):
    sandbox = Sandbox(str(tmp_path / "ws"), timeout=30)
    council = CodeCouncil(make_brain("def test_empty():\n    assert average([]) == 0\n"), sandbox=sandbox, rounds=1, parallel=False)
    tests = "def test_empty():\n    assert average([]) == 0\n\ndef test_basic():\n    assert average([2, 4]) == 3\n"
    new_code, verdict = council.review_and_improve(BUGGY, task="average", tests=tests.replace("assert average([]) == 0", "pass"), max_cycles=1)
    assert "if numbers else 0" in new_code
    assert "improved" in verdict.summary
    unchanged = CodeCouncil(ScriptedBrain(default="no code here"), sandbox=sandbox, rounds=1).improve(BUGGY, verdict)
    assert unchanged == BUGGY
