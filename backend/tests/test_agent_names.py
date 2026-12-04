"""Starting a message with an agent's name switches to that agent and hands it the rest."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.agent import open_app_request, split_first_step  # noqa: E402
from app.profiles import addressed_agent  # noqa: E402

AGENTS = [{"id": "a1", "name": "Nova"}, {"id": "a2", "name": "Atlas"}, {"id": "a3", "name": "Nova Prime"}]
NETFLIX = ("Nova, go to Netflix and go onto my account and then go to the search bar. Put in Cyberpunk and then "
           "click Cyberpunk for me. And play the first episode.")


def test_addressed_agent():
    who, rest = addressed_agent(NETFLIX, AGENTS)
    assert who["id"] == "a1" and rest.startswith("go to Netflix and go onto my account"), rest
    assert addressed_agent("hey atlas: open the notes", AGENTS) == (AGENTS[1], "open the notes")
    assert addressed_agent("Nova Prime, sort the table", AGENTS)[0]["id"] == "a3"  # longest name wins
    assert addressed_agent("Atlas", AGENTS) == (AGENTS[1], "")
    assert addressed_agent("Novacaine is a drug", AGENTS) == (None, "Novacaine is a drug")  # whole word only
    assert addressed_agent("tell Nova hi", AGENTS)[0] is None  # only at the start

    # the rest of the Netflix request launches Netflix directly when computer control is on
    first, after = split_first_step(rest)
    assert open_app_request(first, loose=True) == "Netflix", first
    assert open_app_request("go to the Done column") is None  # strict mode (canvas talk) is unchanged
    print("agent names: all cases pass")


def test_switch_over_websocket(tmp_path=None):
    from app import main
    saved = (main.profiles.agents, main.profiles.active_id, main.profiles._save)
    main.profiles.agents = [{"id": "a1", "name": "Nova", "role": "", "personality": ""},
                            {"id": "a2", "name": "Atlas", "role": "", "personality": ""}]
    main.profiles.active_id = "a1"
    main.profiles._save = lambda: None  # don't touch the real agents.json
    main.gateway.select_profile("offline-demo")
    try:
        with TestClient(main.app).websocket_connect("/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "chat", "text": "Atlas"})
            seen = []
            for _ in range(20):
                m = ws.receive_json()
                seen.append(m)
                if m["type"] == "chat" and m["role"] == "assistant":
                    break
            assert any(m["type"] == "chat" and m.get("text") == "Switched to Atlas." for m in seen), seen
            assert seen[-1]["text"] == "Atlas here — what should I do?"
            assert main.profiles.active_id == "a2" and main.agent.profile["name"] == "Atlas"
    finally:
        main.profiles.agents, main.profiles.active_id, main.profiles._save = saved
        main.agent.profile = main.profiles.active
    print("switch over websocket: ok")


if __name__ == "__main__":
    test_addressed_agent()
    test_switch_over_websocket()
