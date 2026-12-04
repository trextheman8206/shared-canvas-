"""End-to-end tests: a whole TritMind wired together, driven by a scripted (fake) brain."""
import json
import os
import sys
import urllib.error
import urllib.request

import pytest

from tritmind import Config
from tritmind.agent import TritMind
from tritmind.brains import ScriptedBrain

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BUGGY_AVERAGE = "def average(numbers):\n    return sum(numbers) / len(numbers)\n"
FIXED_AVERAGE = "def average(numbers):\n    if not numbers:\n        return 0\n    return sum(numbers) / len(numbers)\n"
AVERAGE_TESTS = "def test_basic():\n    assert average([2, 4]) == 3\n\ndef test_empty():\n    assert average([]) == 0\n"
MEDIAN = (
    "def median(numbers):\n    if not numbers:\n        return 0\n    s = sorted(numbers)\n    n = len(s)\n"
    "    mid = n // 2\n    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2\n"
)
MEDIAN_TESTS = "def test_median():\n    assert median([3, 1, 2]) == 2\n\ndef test_empty():\n    assert median([]) == 0\n"


def fenced(code: str) -> str:
    return f"```python\n{code}```"


def make_brain() -> ScriptedBrain:
    state = {"writes": 0}

    def write_code(messages, tools):
        state["writes"] += 1
        prompt = messages[-1].content
        if "median" in prompt:
            return fenced(MEDIAN)
        return fenced(BUGGY_AVERAGE)  # the first attempt has the classic empty-list bug

    def tests_for(messages, tools):
        return fenced(MEDIAN_TESTS if "median" in messages[-1].content else AVERAGE_TESTS)

    return ScriptedBrain(
        default="1. Handle the empty list first.\n2. Then compute the result.",
        rules=[
            (r"You write precise pytest-style tests", tests_for),
            (r"CURRENT CODE \(it FAILED\)", fenced(FIXED_AVERAGE)),
            (r"memory of past bugs flagged", lambda m, t: fenced(m[-1].content.split("```python\n", 1)[1].split("```", 1)[0])),
            (r"Write the complete solution", write_code),
            (r"calculate 2\+3\*4", lambda m, t: "Done: the answer is 14." if any(x.role == "tool" for x in m) else
             '<tool_call>\n{"name": "calculator", "arguments": {"expression": "2+3*4"}}\n</tool_call>'),
        ],
    )


@pytest.fixture
def ai(tmp_path):
    cfg = Config(name="Testy", brain="mock", data_dir=str(tmp_path / "mind"), verbose=False, use_council=False, sandbox_timeout=30)
    mind = TritMind(cfg, brain=make_brain(), confirm=lambda question: False)
    yield mind
    mind.save()


def test_wakes_up_with_all_parts(ai):
    for part in ("brain", "memory", "emotions", "bugbrain", "sandbox", "tools", "thinker", "council", "coder", "video"):
        assert getattr(ai, part) is not None, part
    names = set(ai.tools.names())
    assert {"run_python", "calculator", "remember", "recall", "look_at_image", "watch_video", "think_deeply", "ask_council"} <= names
    assert len(ai.emotions.trit_string()) == 26
    status = ai.status()
    assert status["name"] == "Testy" and "memory" in status


def test_chat_with_a_tool_call_and_feelings(ai):
    before = ai.emotions.trit_string()
    answer = ai.chat("thank you so much! please calculate 2+3*4")
    assert "14" in answer
    tool_msgs = [m for m in ai.history if m.role == "tool"]
    assert tool_msgs and "14" in tool_msgs[0].content
    assert ai.emotions.trit_string() != before or ai.emotions.history  # gratitude/praise registered


def test_coding_loop_learns_from_a_bug_and_recalls_it(ai):
    first = ai.code("Write a function average(numbers) that returns the mean of a list of numbers. An empty list returns 0.")
    assert first.passed, first.output
    assert first.attempts == 2  # failed once (ZeroDivisionError), then fixed
    assert first.lessons_learned, "a lesson should be written after fixing the bug"
    lessons = ai.bugbrain.all_lessons()
    assert any("ZeroDivisionError" in (l.signature or l.error_type) for l in lessons)
    kinds = {item.kind for item in ai.memory.all()}
    assert {"episode", "skill", "lesson"} <= kinds

    second = ai.code("Write a function median(numbers) for a list of numbers. An empty list returns 0.")
    assert second.passed
    assert set(first.lessons_learned) & set(second.lessons_used), "the lesson from the similar project should be recalled"


def test_think_debate_look_teach_sleep(ai, tmp_path):
    thought = ai.think("What is 2+2?", depth=2)
    assert thought.answer
    verdict = ai.debate("def f(x):\n    return x * 2\n", task="double a number")
    assert verdict.verdict in ("approve", "revise", "reject")
    assert ai.look("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "what is it?")
    item = ai.teach("Always use `with open(...)` so files get closed.")
    assert item.kind == "note"
    assert any("with open" in l.text for l in ai.bugbrain.all_lessons())
    report = ai.sleep()
    assert "feelings" in report
    assert os.path.exists(os.path.join(ai.config.data_dir, "emotions.json"))


def test_video_learning_from_a_transcript(ai):
    lesson = ai.video.learn_from_transcript(
        "In this video we learn list comprehensions. squares = [x * x for x in range(5)] gives the first five squares. "
        "A common pitfall is forgetting that range stops before the end value.",
        source="test transcript",
        title="List comprehensions",
        verify_code=False,
        quiz=False,
    )
    assert lesson.title
    assert isinstance(lesson.memory_ids, list)


def test_server_round_trip(ai):
    from tritmind.server import serve

    server = serve(ai, port=0)
    try:
        with urllib.request.urlopen(server.url + "/health", timeout=10) as resp:
            assert json.loads(resp.read())["ok"] is True
        with pytest.raises(urllib.error.HTTPError) as info:
            urllib.request.urlopen(server.url + "/emotions", timeout=10)
        assert info.value.code == 401
        headers = {"Authorization": f"Bearer {server.token}", "Content-Type": "application/json"}
        req = urllib.request.Request(server.url + "/emotions", headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert "describe" in json.loads(resp.read())["result"]
        body = json.dumps({"message": "please calculate 2+3*4"}).encode()
        req = urllib.request.Request(server.url + "/chat", data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            assert "14" in json.loads(resp.read())["result"]["reply"]
    finally:
        server.stop()


def test_notebook_embeds_every_source_file():
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    try:
        import build_notebook
    finally:
        sys.path.pop(0)
    nb = build_notebook.build_notebook()
    json.dumps(nb)  # serialisable
    written = {}
    for cell in nb["cells"]:
        src = "".join(cell["source"])
        if cell["cell_type"] == "code" and src.startswith("%%writefile "):
            first, body = src.split("\n", 1)
            written[first.split(" ", 1)[1].replace("/content/", "")] = body
    sources = build_notebook.source_files()
    assert sorted(written) == sorted(sources)
    for rel in sources:
        with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
            assert written[rel].rstrip("\n") == fh.read().rstrip("\n"), rel
