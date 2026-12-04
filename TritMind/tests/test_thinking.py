import json

import pytest

from tritmind.brains import ScriptedBrain
from tritmind.emotions import EmotionEngine
from tritmind.memory import MemoryStore
from tritmind.thinking import DeepThinker, ThoughtResult


def good_brain():
    return ScriptedBrain(
        default="The answer is 42.",
        rules=[
            (r"different approaches|distinct approaches|approaches", json.dumps({"approaches": ["Brute force", "Use math", "Look it up"]})),
            (r"[Ss]core", json.dumps({"scores": [{"score": 6, "critique": "slow"}, {"score": 9, "critique": "elegant"}, {"score": 3, "critique": "lazy"}]})),
            (r"[Cc]ritique|flaws", json.dumps({"score": 9, "flaws": [], "verdict": 1})),
        ],
    )


@pytest.mark.parametrize("depth, strategy", [(0, "direct"), (1, "chain"), (2, "tree"), (3, "tree+vote")])
def test_every_depth_answers(depth, strategy):
    brain = good_brain()
    result = DeepThinker(brain).think("What is six times seven?", depth=depth)
    assert isinstance(result, ThoughtResult) and result.strategy == strategy and result.depth == depth
    assert result.answer.strip()
    assert depth == 0 and len(brain.calls) == 1 or depth > 0
    assert result.trace() and result.to_dict()["answer"] == result.answer


def test_deeper_means_more_calls():
    counts = []
    for depth in range(4):
        brain = good_brain()
        DeepThinker(brain).think("q", depth=depth)
        counts.append(len(brain.calls))
    assert counts[0] == 1 and counts[1] == 1 and counts[2] > counts[1] and counts[3] > counts[2]


def test_garbage_json_still_gives_an_answer():
    result = DeepThinker(ScriptedBrain(default="Honestly I'm not sure, maybe 7?")).think("hard question", depth=3)
    assert result.answer.strip()


def test_emotions_choose_depth_and_memory_is_used():
    emotions = EmotionEngine()
    emotions.set("doubtful")
    memory = MemoryStore(None)
    memory.add("knowledge", "Six times seven is forty-two (multiplication table).")
    brain = good_brain()
    thinker = DeepThinker(brain, emotions=emotions, memory=memory, base_depth=1)
    result = thinker.think("what is six times seven")
    assert result.depth == 2  # doubt -> one level deeper
    assert any("forty-two" in c["messages"][-1].content for c in brain.calls)


def test_plan_reflect_and_critique():
    thinker = DeepThinker(ScriptedBrain(default="1. Read input\n2. Compute\n3. Print"))
    assert "1." in thinker.plan("sum numbers")
    assert thinker.reflect_on_error("sum numbers", "print(sum(x))", "NameError: name 'x' is not defined")
    crit = DeepThinker(ScriptedBrain(default=json.dumps({"score": 3, "flaws": ["wrong"], "verdict": -1}))).critique("q", "a")
    assert crit["score"] == 3 and crit["flaws"] == ["wrong"]
