"""Continue-from-your-help, chained steps, staying in the right app, app guides, settings, the local
AI's own buttons/tools folder, and MCP servers. No real desktop is touched."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent import app_guide, prioritize_elements, search_term  # noqa: E402
from app.ai_space import AISpace  # noqa: E402
from app.gateway.base import Completion, ToolCall  # noqa: E402
from app.mcp_client import MCPManager  # noqa: E402
from app.overlay import NullOverlay  # noqa: E402
from app.settings import Settings  # noqa: E402

TESTS = Path(__file__).resolve().parent


def test_search_term_and_continue_steps():
    from app.main import _continue_steps
    assert search_term("go to the search bar and look up Cyberpunk for me") == "Cyberpunk"
    assert search_term("1. Open Netflix. 2. Search for Cyberpunk Edgerunners. 3. Play it") == "Cyberpunk Edgerunners"
    assert search_term("put in “Arcane” and play the first episode") == "Arcane"
    assert search_term("go to the search bar") is None
    req = "open Netflix, go to my account, then look up Cyberpunk and play episode 1"
    assert _continue_steps(['click Button "Jamie" in "Netflix"', 'click Button "Search" in "Netflix"'], req) == [
        {"action": "type", "text": "Cyberpunk"}, {"action": "key", "keys": "enter"}]
    assert _continue_steps(['click Edit "Titles, people, genres" in "Netflix"'], req)[0]["text"] == "Cyberpunk"
    assert _continue_steps(['click Button "Jamie" in "Netflix"'], req) == []      # not a search box
    assert _continue_steps(['type "Cyberpunk"'], req) == []                          # already typed it
    print("search term + continue steps: ok")


def test_guides_and_elements():
    assert app_guide("make a 3D model inside of Blender")[0] == "blender"
    assert "F3" in app_guide("", "Blender")[1]
    assert app_guide("what's 2 + 2") is None
    elements = [f'[{i}] Button "Thing {i}"' for i in range(1, 120)] + ['[120] Button "Search"']
    short = prioritize_elements("click the search button", elements, 30)
    assert short[0] == '[120] Button "Search"' and len(short) == 31 and "more not shown" in short[-1]
    print("app guides + shorter element lists: ok")


def scripted_turn(replies, request, focus=None, queued=None, fake_shot=True, during=None):
    """One agent turn with a scripted model and fake computer actions; returns (actions, model inputs, chats)."""
    from app import main
    agent = main.agent
    script, inputs, actions, looks, chats = list(replies), [], [], [], []

    async def fake_complete(tier, messages, tools, telemetry):
        inputs.append(messages)
        return script.pop(0)

    async def fake_computer(args, look=True):
        if detour := agent._off_task_app(args.get("action", ""), args):
            return {"ok": False, "error": detour}, None
        actions.append(args)
        looks.append(look)
        if not look:
            return {"ok": True, "action": args.get("action")}, None
        return {"ok": True, "elements": ['[2] Button "Search"']}, [{"media_type": "image/jpeg", "data": "", "width": 10, "height": 10}]

    async def capture(msg):
        if msg.get("type") == "chat" and msg.get("role") == "assistant":
            chats.append(msg["text"])
        if msg.get("type") == "chat" and msg.get("role") == "system":
            raise AssertionError(msg["text"])

    saved = (main.gateway.complete, agent._execute_computer, agent.computer_mode, agent.profile, agent.hub.broadcast,
             main.computer.overlay, agent.history, agent.memories, agent.focus_app, agent.mcp, agent.ai_space)
    main.gateway.complete, agent._execute_computer = fake_complete, fake_computer
    agent.computer_mode, agent.profile, agent.memories, agent.mcp, agent.ai_space = "auto", None, None, None, None
    agent.hub.broadcast = capture
    main.computer.overlay = agent.computer.overlay = NullOverlay()
    agent._last_shot = {"elements": ['[2] Button "Search"'], "width": 1280, "height": 720}
    agent.history, agent.focus_app, agent.queued_actions = [], focus, list(queued or [])
    try:
        async def go():
            agent.submit(request)
            helper = asyncio.create_task(during(agent)) if during else None
            await agent._task
            if helper:
                await helper
        asyncio.run(go())
        return actions, looks, inputs, chats
    finally:
        (main.gateway.complete, agent._execute_computer, agent.computer_mode, agent.profile, agent.hub.broadcast,
         main.computer.overlay, agent.history, agent.memories, agent.focus_app, agent.mcp, agent.ai_space) = saved
        agent.computer.overlay = main.computer.overlay
        agent.queued_actions = []


def test_chained_steps_and_continue():
    # one reply: click the search box, type, press enter → runs back to back, one screenshot at the end
    calls = [ToolCall("a", "computer", {"action": "click", "element": 2}),
             ToolCall("b", "computer", {"action": "type", "text": "Cyberpunk"}),
             ToolCall("c", "computer", {"action": "key", "keys": "enter"})]
    actions, looks, inputs, chats = scripted_turn([Completion(tool_calls=calls), Completion("Searched for Cyberpunk."),
                                                   Completion("Checked: the results show Cyberpunk.")],
                                                  "click the search button and look up cyberpunk")
    assert [a["action"] for a in actions] == ["screenshot", "click", "type", "key"], actions
    assert looks == [True, False, False, True]                                  # no screenshots in between
    assert len(inputs) == 3 and chats == ["Checked: the results show Cyberpunk."]
    assert "check your work" in inputs[2][-1]["content"] and "look up cyberpunk" in inputs[2][-1]["content"]

    # after the human clicked the search box for it: type + enter run first, before the model is asked
    actions, looks, inputs, chats = scripted_turn([Completion("Done — it's searching."), Completion("Checked: it's searching.")],
                                                  "carry on: look up Cyberpunk for me",
                                                  queued=[{"action": "type", "text": "Cyberpunk"}, {"action": "key", "keys": "enter"}])
    assert [a["action"] for a in actions[:2]] == ["type", "key"] and actions[0]["text"] == "Cyberpunk"
    assert "screenshot" not in [a["action"] for a in actions]                   # the last queued step looked already
    print("chained steps + continue from your help: ok")


def test_stays_in_the_app():
    calls = [ToolCall("a", "computer", {"action": "open_app", "name": "NotebookLM"})]
    actions, looks, inputs, chats = scripted_turn(
        [Completion(tool_calls=calls), Completion(tool_calls=[ToolCall("b", "computer", {"action": "key", "keys": "f3"})]),
         Completion("Added a cube.")], "make a 3D model inside of Blender using computer use", focus="Blender")
    assert not any(a.get("name") == "NotebookLM" for a in actions)              # the detour was refused
    refusal = json.loads(inputs[1][-1]["content"])
    assert "Stay in Blender" in refusal["error"]
    system = inputs[0][0]["content"]
    assert "You are working in Blender" in system and "F3 opens the command search" in system
    print("stays in the app + Blender guide: ok")


def test_settings_ai_space_and_mcp():
    tmp = Path(tempfile.mkdtemp())
    s = Settings(tmp / "settings.json")
    assert s.get("border") == "aurora" and s.get("speed") == "normal"
    s.update({"border": "ember", "speed": "fast", "max_elements": 999})
    assert Settings(tmp / "settings.json").get("border") == "ember" and s.get("max_elements") == 150
    for bad in ({"border": "rainbow"}, {"speed": "warp"}, {"nope": 1}, {"mcp_servers": [{"name": "x y", "command": "a"}]}):
        try:
            s.update(bad)
            raise AssertionError(f"should reject {bad}")
        except ValueError:
            pass
    assert len(s.describe()["border_styles"]) == 6

    space = AISpace(tmp / "ai_space")
    b = space.add_button("Find my show", "open Netflix and look up Cyberpunk", "🎬", agent="Nova")
    assert space.buttons()[0]["label"] == "Find my show" and b["icon"] == "🎬"
    path = space.create_tool("Mood board", "<div id=x>hi</div><script>CW.ready({name:'Mood board'},{})</script>",
                             "Pin colours", "🎨")
    text = path.read_text("utf-8")
    assert path.parent == tmp / "ai_space" / "tools" and '<meta name="cw-icon" content="🎨">' in text
    from app.tools import ToolRegistry
    reg = ToolRegistry(tmp / "tools", tmp / "none", ai_dir=space.tools_dir)
    made = [t for t in reg.list() if t.get("ai")]
    assert made and made[0]["name"] == "Mood board" and made[0]["icon"] == "🎨"
    assert space.remove_button("find my show") and space.buttons() == []
    try:
        space.create_tool("../../evil", "<b>x</b>")  # names are slugged: it can only write inside ai_space/tools
        assert all(p.parent == space.tools_dir for p in space.tools_dir.parent.rglob("*.html"))
    except ValueError:
        pass

    mcp = MCPManager()
    asyncio.run(mcp.configure([{"name": "fake", "command": sys.executable, "args": [str(TESTS / "fake_mcp_server.py")]}]))
    try:
        assert mcp.describe() == [{"name": "fake", "ok": True, "error": None, "tools": ["add"]}]
        spec = mcp.tool_specs()[0]
        assert spec["name"] == "mcp__fake__add" and "Add two numbers" in spec["description"]
        assert asyncio.run(mcp.call("mcp__fake__add", {"a": 2, "b": 3})) == "2 + 3 = 5"
        asyncio.run(mcp.configure([{"name": "broken", "command": "definitely-not-a-real-program-xyz"}]))
        assert mcp.describe()[0]["ok"] is False and mcp.tool_specs() == []
    finally:
        mcp.shutdown()
    print("settings + AI space + MCP: ok")


if __name__ == "__main__":
    test_search_term_and_continue_steps()
    test_guides_and_elements()
    test_chained_steps_and_continue()
    test_stays_in_the_app()
    test_settings_ai_space_and_mcp()
