"""The agent can switch the canvas to another tool: by plain request (no model needed), and the
tool list / open_canvas_tool function are offered to the model."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.agent import match_canvas_tool  # noqa: E402
from app.main import agent, app, gateway  # noqa: E402

TOOLS = [{"id": "sample-kanban", "name": "Kanban board"}, {"id": "sample-brief", "name": "Project brief"},
         {"id": "sample-notes", "name": "Notes"}]


def test_match():
    assert match_canvas_tool("the brief", TOOLS)["id"] == "sample-brief"
    assert match_canvas_tool("kanban", TOOLS)["id"] == "sample-kanban"
    assert match_canvas_tool("sample-notes", TOOLS)["id"] == "sample-notes"
    assert match_canvas_tool("project", TOOLS)["id"] == "sample-brief"
    assert match_canvas_tool("spotify", TOOLS) is None


def until(ws, pred, limit=80):
    for _ in range(limit):
        m = ws.receive_json()
        if m["type"] == "tool_loaded":  # act like the browser: the new iframe reports ready
            ws.send_json({"type": "tool_ready", "tool_id": m["snapshot"]["tool"]["id"],
                          "manifest": {"name": m["snapshot"]["tool"]["name"], "description": "test tool"},
                          "state": {"goal": ""}})
        if pred(m):
            return m
    raise AssertionError("condition never met")


def test_switch():
    gateway.select_profile("offline-demo")
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "chat", "text": "switch to the project brief"})
        loaded = until(ws, lambda m: m["type"] == "tool_loaded")
        assert loaded["snapshot"]["tool"]["id"] == "sample-brief"
        reply = until(ws, lambda m: m["type"] == "chat" and m["role"] == "assistant")
        assert reply["text"] == "Opened Project brief on the canvas.", reply["text"]

        ws.send_json({"type": "chat", "text": "open the kanban board"})
        loaded = until(ws, lambda m: m["type"] == "tool_loaded")
        assert loaded["snapshot"]["tool"]["id"] == "sample-kanban"
        until(ws, lambda m: m["type"] == "chat" and m["role"] == "assistant")

        # a chain: the switch happens directly, the rest goes to the model as a plain request
        ws.send_json({"type": "chat", "text": "switch to the project brief, then set goal to Ship it"})
        until(ws, lambda m: m["type"] == "tool_loaded")
        patch = until(ws, lambda m: m["type"] == "patch" and m["source"] == "ai")
        assert patch["patch"] == {"goal": "Ship it"}, patch

    names = [t["name"] for t in agent._tools()]
    assert "open_canvas_tool" in names
    assert "Project brief" in agent._system_prompt()  # the other tools are listed for the model
    print("canvas switching: all checks pass")


if __name__ == "__main__":
    test_match()
    test_switch()
