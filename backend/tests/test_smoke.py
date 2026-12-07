"""End-to-end smoke test of the WebSocket loop using the offline mock model.

Run from backend/:  .venv\\Scripts\\python -m pytest -q   (or just: python tests/test_smoke.py)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app, gateway  # noqa: E402

INITIAL = {
    "card:auth": {"title": "Wire up OAuth login", "column": "doing", "order": 1},
    "card:logo": {"title": "Pick a logo direction", "column": "done", "order": 1},
}
MANIFEST = {"name": "Kanban", "actions": {"clear_done": {"description": "delete done cards"}}}


def until(ws, predicate, limit=60):
    seen = []
    for _ in range(limit):
        msg = ws.receive_json()
        seen.append(msg)
        if predicate(msg):
            return msg, seen
    raise AssertionError(f"condition never met; saw {[m['type'] for m in seen]}")


def is_reply(m):
    return m["type"] == "chat" and m["role"] in ("assistant", "system")


def test_collaborative_loop():
    gateway.select_profile("offline-demo")
    client = TestClient(app)
    with client.websocket_connect("/ws") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"  # the open tool depends on which test ran first; the next step resets it
        cid = hello["client_id"]

        ws.send_json({"type": "load_tool", "tool_id": "sample-kanban"})  # reset for a clean run
        until(ws, lambda m: m["type"] == "tool_loaded")
        ws.send_json({"type": "tool_ready", "tool_id": "sample-kanban", "manifest": MANIFEST, "state": INITIAL})
        sync, _ = until(ws, lambda m: m["type"] == "sync")
        assert sync["snapshot"]["state"] == INITIAL

        # 1. AI creates a card via a tool call, broadcast as an ai patch
        ws.send_json({"type": "chat", "text": "add Write docs to doing"})
        reply, seen = until(ws, is_reply)
        patches = [m for m in seen if m["type"] == "patch" and m["source"] == "ai"]
        assert patches, "expected an AI patch"
        (card_id, card), = patches[0]["patch"].items()
        assert card["title"] == "Write docs" and card["column"] == "doing"
        assert any(m["type"] == "telemetry" and m["stage"] == "route" for m in seen)
        print("AI reply:", reply["text"])

        # 2. Human focuses a card -> AI write is rejected, human edit wins
        ws.send_json({"type": "focus", "id": "card:auth", "active": True})
        until(ws, lambda m: m["type"] == "locks" and "card:auth" in m["locks"])
        ws.send_json({"type": "human_patch", "patch": {"card:auth": {**INITIAL["card:auth"], "title": "OAuth + SSO"}}})
        human, _ = until(ws, lambda m: m["type"] == "patch" and m["source"] == "human")
        assert human["origin"] == cid
        ws.send_json({"type": "chat", "text": "move OAuth to done"})
        # Its plan ("Planning 1 change…") is a message of its own now; the summary after the tool ran says what was skipped.
        reply, seen = until(ws, lambda m: is_reply(m) and "Planning" not in m.get("text", ""))
        assert any(m["type"] == "telemetry" and m["stage"] == "blocked" for m in seen), f"AI should be blocked: {seen}"
        assert "editing" in reply["text"]
        print("Blocked reply:", reply["text"])

        # 3. Action round-trip: the server asks this client's iframe to run clear_done
        ws.send_json({"type": "focus", "id": "card:auth", "active": False})
        ws.send_json({"type": "chat", "text": "clear done"})
        call, _ = until(ws, lambda m: m["type"] == "invoke_action" or is_reply(m))
        assert call["type"] == "invoke_action" and call["name"] == "clear_done", call
        ws.send_json({"type": "action_patch", "patch": {"card:logo": None}})
        ws.send_json({"type": "action_result", "call_id": call["call_id"], "ok": True, "result": {"deleted": 1}})
        reply, _ = until(ws, is_reply)
        print("Action reply:", reply["text"])
    print("smoke test passed")


if __name__ == "__main__":
    test_collaborative_loop()
