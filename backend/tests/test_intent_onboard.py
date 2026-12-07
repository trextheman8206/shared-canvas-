"""Phase 4 (app/intent_onboard.py): an MCP server's tools are learned from their own descriptions, for chips and the model."""
import asyncio
from types import SimpleNamespace

from app.intent import Intents
from app.intent_model import IntentModel, EXTRA
from app.intent_onboard import MCPOnboarding, examples_for


class FakeMCP:
    def __init__(self, tools):
        self.tools = tools
        self.servers = {"github": SimpleNamespace(name="github", error=None, tools=tools)}

    def tool_specs(self, only=None, words=None):
        return [{"name": f"mcp__github__{t['name']}", "description": f"[MCP server github] {t['description']}", "parameters": {}} for t in self.tools]


TOOLS = [{"name": "create_issue", "description": "Creates a new issue in a GitHub repository. Needs a title."},
         {"name": "searchRepositories", "description": "Searches GitHub for repositories matching a query."}]


def test_ways_of_asking_come_from_the_tools_own_words():
    phrase, asks = examples_for("github", "create_issue", "Creates a new issue in a GitHub repository. Needs a title.")
    assert phrase == "Create issue"
    assert "create issue" in asks and "use github to create issue" in asks and "create a new issue in a GitHub repository" in asks
    assert examples_for("x", "searchRepositories", "Searches for things.")[0] == "Search repositories"


def test_new_tools_are_learned_kept_and_dropped_when_gone(tmp_path):
    mcp = FakeMCP(list(TOOLS))
    ob = MCPOnboarding(lambda: mcp, tmp_path / "mcp.json")
    assert ob.scan(force=True) == 2 and set(ob.tools) == {"mcp__github__create_issue", "mcp__github__searchRepositories"}
    assert ob.scan(force=True) == 0  # nothing new
    assert set(MCPOnboarding(lambda: mcp, tmp_path / "mcp.json").tools) == set(ob.tools)  # kept after a restart
    mcp.tools[:] = TOOLS[:1]
    mcp.servers["github"].tools = mcp.tools
    ob.scan(force=True)
    assert set(ob.tools) == {"mcp__github__create_issue"}


def test_a_sleeping_server_keeps_what_was_learned(tmp_path):
    mcp = FakeMCP(list(TOOLS))
    ob = MCPOnboarding(mcp, tmp_path / "mcp.json")
    ob.scan(force=True)
    mcp.tools = []
    mcp.servers["github"] = SimpleNamespace(name="github", error="stopped", tools=[])
    ob.scan(force=True)
    assert len(ob.tools) == 2


def test_typing_shows_mcp_chips_that_only_fill_the_box(tmp_path):
    ob = MCPOnboarding(FakeMCP(list(TOOLS)), tmp_path / "mcp.json")
    ob.scan(force=True)
    intents = Intents(SimpleNamespace(smart_home=None, busy=False), lambda: [], None, None, None, ob)
    found = asyncio.run(intents.read("create iss"))
    assert found["ready"] is None
    assert found["chips"][0] == {"label": "Create issue (github)", "text": "Use github to create issue: ", "mcp": True,
                                 "about": "Creates a new issue in a GitHub repository"}


def test_the_model_learns_mcp_tools_and_the_ai_is_offered_them(tmp_path):
    from app import intent_model
    from app.agent import Agent
    mcp = FakeMCP(list(TOOLS))
    ob = MCPOnboarding(mcp, tmp_path / "mcp.json")
    ob.scan(force=True)
    m = IntentModel(tmp_path / "m.npz")
    m.train(m.examples(None, None, ob) + [(t, tool) for tool, texts in EXTRA.items() for t in texts] * 2)
    assert m.predict("open a new issue in my github repository")[0][0] == "mcp__github__create_issue"
    intent_model.current = m
    try:
        fake = SimpleNamespace(_actor_context=SimpleNamespace(get=lambda: None), gateway=SimpleNamespace(selection={}),
                               current_request="please create a new issue in the github repository", mcp=mcp)
        assert [t["name"] for t in Agent._intent_tools(fake, [])] == ["mcp__github__create_issue"]
    finally:
        intent_model.current = None
