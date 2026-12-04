"""A model that *says* "I clicked the search button" without calling a tool gets pushed to really do
it; the chat history records what actually ran; a model that keeps pretending is reported honestly.
Uses a scripted model and fake computer actions — nothing touches the real desktop."""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent import claims_done  # noqa: E402
from app.gateway.base import Completion, ToolCall  # noqa: E402
from app.overlay import NullOverlay  # noqa: E402

ELEMENTS = ['[1] button "Home"', '[2] button "Search"', '[3] button "Jamie"']


def test_claims_detector():
    for fake in ("I clicked on the search button.", 'I typed "Cyberpunk" into the search bar.',
                 'I clicked on your account "Jamie".', "I've opened Netflix for you.", "Just pressed Enter."):
        assert claims_done(fake), fake
    for honest in ("Which profile should I pick?", "Let me look at the screen.", "Netflix isn't installed."):
        assert not claims_done(honest), honest
    print("claims detector: all cases pass")


def run_turn(replies, request="click on the search button and look up cyberpunk"):
    """Run one agent turn in computer mode with a scripted model; returns (chat replies, actions run, model inputs)."""
    from app import main
    agent = main.agent
    script, seen_inputs, actions, chats = list(replies), [], [], []

    async def fake_complete(tier, messages, tools, telemetry):
        seen_inputs.append(messages)
        return script.pop(0)

    async def fake_computer(args, look=True):
        actions.append(args)
        if not look:
            return {"ok": True, "action": args.get("action")}, None
        return {"ok": True, "action": args.get("action"), "screen": "1280x720", "elements": ELEMENTS}, None

    async def capture(msg):
        if msg.get("type") == "chat" and msg.get("role") == "assistant":
            chats.append(msg["text"])
        if msg.get("type") == "chat" and msg.get("role") == "system":
            raise AssertionError(f"agent failed: {msg.get('text')}")

    saved = (main.gateway.complete, agent._execute_computer, agent.computer_mode, agent.profile, agent.hub.broadcast,
             main.computer.overlay, agent.history, agent.memories)
    main.gateway.complete = fake_complete
    agent._execute_computer = fake_computer
    agent.computer_mode, agent.profile, agent.memories = "ask", None, None
    agent.hub.broadcast = capture
    main.computer.overlay = agent.computer.overlay = NullOverlay()
    agent._last_shot = {"elements": ELEMENTS, "width": 1280, "height": 720}
    agent.history = []
    try:
        async def go():
            agent.submit(request)
            await agent._task
        asyncio.run(go())
        return chats, actions, seen_inputs, list(agent.history)
    finally:
        (main.gateway.complete, agent._execute_computer, agent.computer_mode, agent.profile, agent.hub.broadcast,
         main.computer.overlay, agent.history, agent.memories) = saved
        agent.computer.overlay = main.computer.overlay


def test_fake_claim_is_pushed_then_really_done():
    click = ToolCall(id="c1", name="computer", arguments={"action": "click", "element": 2})
    chats, actions, inputs, history = run_turn([
        Completion(content="I clicked on the search button."),        # a lie: no tool call
        Completion(content="", tool_calls=[click]),                    # pushed → really clicks
        Completion(content="Done — I clicked Search."),               # true now
    ])
    assert any(a.get("action") == "click" and a.get("element") == 2 for a in actions), actions
    push = inputs[1][-1]["content"]
    assert "did NOT call any tool" in push and '[2] button "Search"' in push, push   # told the truth + pointed at Search
    assert chats == ["Done — I clicked Search."]
    note = history[-1]["content"]
    assert note.startswith("[Tools that really ran this turn: click") and "Done" in note, note
    print("fake claim pushed, then really done: ok")


def test_model_that_keeps_pretending_is_reported_honestly():
    lie = "I clicked on the search button."
    chats, actions, inputs, history = run_turn([Completion(content=lie)] * 4)
    assert not [a for a in actions if a.get("action") != "screenshot"]   # nothing was clicked
    assert len(chats) == 1 and chats[0].startswith("I have to be honest") and "didn't actually do" in chats[0]
    assert history[-1]["content"].startswith("[No tools ran this turn")
    print("persistent pretending reported honestly: ok")


def test_follow_up_gets_a_fresh_screenshot():
    from app import main
    main.agent._last_turn_used_computer = True
    chats, actions, inputs, history = run_turn([Completion(content="Which result do you want?")],
                                               request="can you now do the next part")
    assert actions and actions[0] == {"action": "screenshot"}, actions  # looked at the screen before answering
    main.agent._last_turn_used_computer = False
    print("follow-up gets a screenshot: ok")


if __name__ == "__main__":
    test_claims_detector()
    test_fake_claim_is_pushed_then_really_done()
    test_model_that_keeps_pretending_is_reported_honestly()
    test_follow_up_gets_a_fresh_screenshot()
