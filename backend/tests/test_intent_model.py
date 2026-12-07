"""The tiny intent model (app/intent_model.py): learns from examples, guesses the tool, and helps the AI get the right one."""
import asyncio
from types import SimpleNamespace

from app import intent_model
from app.intent import Intents
from app.intent_model import IntentModel

ROWS = [(t, tool) for tool, texts in intent_model.EXTRA.items() for t in texts] * 2


def trained(tmp_path):
    m = IntentModel(tmp_path / "m.npz")
    report = m.train(ROWS)
    m.save()
    return m, report


def test_it_learns_saves_and_loads(tmp_path):
    m, report = trained(tmp_path)
    assert 0 <= report["accuracy"] <= 1 and report["checked_on"] > 0 and "confident_accuracy" in report  # measured on examples it never saw
    again = IntentModel(tmp_path / "m.npz")
    assert again.ready and again.predict("is my laptop running hot")[0][0] == "terminal"


def test_it_only_guesses_tools_when_sure(tmp_path):
    m, _ = trained(tmp_path)
    assert m.guess("is my laptop running hot")[0] == "terminal"
    assert m.guess("write me a poem about the sea") is None  # ordinary messages: no tool
    assert m.guess("hot") is None  # too little to go on


def test_a_sure_guess_becomes_marked_chips(tmp_path):
    m, _ = trained(tmp_path)

    class Agent:
        smart_home = None
        busy = False
    intents = Intents(Agent(), lambda: ["Kanban"], None, m, None)
    chips = asyncio.run(intents.read("is my laptop running hot"))["chips"]
    assert chips and all(c.get("guess") for c in chips) and chips[0]["text"] == "check my temperature"
    assert asyncio.run(intents.read("is my laptop running hot"))["ready"] is None  # a guess never runs anything by itself


def test_the_ai_is_offered_the_tool_it_means_only_when_safe(tmp_path):
    from app.agent import Agent, TERMINAL_TOOL
    m, _ = trained(tmp_path)
    intent_model.current = m
    try:
        fake = SimpleNamespace(_actor_context=SimpleNamespace(get=lambda: None), gateway=SimpleNamespace(selection={}),
                               current_request="is my laptop running hot", terminal=object(), schedule=None, smart_home=None, gmail_actions=None,
                               automation=None, clipboard=None, picture_fix=None, memories=None)
        assert [t["name"] for t in Agent._intent_tools(fake, [])] == [TERMINAL_TOOL["name"]]
        assert Agent._intent_tools(fake, [TERMINAL_TOOL]) == []  # already offered
        fake.gateway.selection = {"untrusted": True}
        assert Agent._intent_tools(fake, []) == []
        fake.gateway.selection, fake._actor_context = {}, SimpleNamespace(get=lambda: "someone-else")
        assert Agent._intent_tools(fake, []) == []  # other people never get extra tools
    finally:
        intent_model.current = None
