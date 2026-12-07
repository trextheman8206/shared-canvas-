"""The per-person features through the real servers: what users can do, and what they still can't.

Run from backend/:  .venv\\Scripts\\python -m pytest -q tests/test_people_e2e.py
"""
import asyncio
import json
import re
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_remote_users import host_client, is_idle, next_where, open_ws, user_client  # noqa: E402

TOOL_HTML = """<!doctype html><html><head><title>Tiny</title></head><body><script>
CW.ready({name:"Tiny",description:"t",elements:{},actions:{}},{x:1});</script></body></html>"""


def test_me_routes_need_a_sign_in_and_ignore_a_claimed_actor(stack):
    control, base, _ = stack
    assert httpx.get(f"{base}/api/me/chats").status_code == 401
    alice, alice_id = user_client(control, base, "meA")
    bob, bob_id = user_client(control, base, "meB")
    alice.post("/api/me/chats", json={"title": "Alice only"})
    # Bob claims to be Alice and to be the host: the server uses his own sign-in either way.
    for spoof in (alice_id, "host"):
        titles = [c["title"] for c in bob.get("/api/me/chats", params={"actor": spoof}).json()["chats"]]
        assert "Alice only" not in titles
    assert bob.get("/api/me/claude").status_code == 403
    assert bob.post("/api/me/share", json={"kind": "api", "ref": "x", "shared": True}).status_code == 403
    assert bob.get("/api/me/..%2f..%2fsettings").status_code == 404, "no walking out of /api/me"


def test_users_add_their_own_tools_and_only_they_see_them(stack):
    control, base, _ = stack
    host = host_client(base)
    alice, _ = user_client(control, base, "toolA")
    bob, _ = user_client(control, base, "toolB")
    made = alice.post("/api/me/tools", files={"file": ("tiny.html", TOOL_HTML, "text/html")})
    assert made.status_code == 200
    tool_id = made.json()["id"]
    kinds = {i["kind"] for i in alice.get("/api/me/collective").json()["items"]}
    assert "html" in kinds
    mine = [i for i in alice.get("/api/me/collective").json()["items"] if i["ref"] == tool_id]
    assert mine and mine[0]["mine"] and mine[0]["usable"]
    assert not [i for i in bob.get("/api/me/collective").json()["items"] if i["ref"] == tool_id]
    assert alice.get(f"/api/me/tools/{tool_id}/html").status_code == 200
    assert bob.get(f"/api/me/tools/{tool_id}/html").status_code == 404
    for_host = [i for i in host.get("/api/me/collective").json()["items"] if i["ref"] == tool_id]
    assert for_host and not for_host[0]["usable"], "the host can see and remove it, but their agent never runs it"
    from app.main import registry
    assert tool_id not in {t["id"] for t in registry.list()}, "a user's tool text must never reach the host's prompt"
    assert host.delete(f"/api/me/tools/{tool_id}").status_code == 200


def test_user_files_are_private_and_never_run_in_the_browser(stack):
    control, base, _ = stack
    alice, _ = user_client(control, base, "fileA")
    bob, _ = user_client(control, base, "fileB")
    page = alice.post("/api/me/assets", files={"file": ("page.html", "<script>alert(1)</script>", "text/html")}).json()
    url = page["url"]
    got = alice.get(url, params={"inline": 1})
    assert got.status_code == 200 and got.text.startswith("<script>")
    assert got.headers["content-type"] == "application/octet-stream" and "attachment" in got.headers["content-disposition"]
    assert got.headers["x-content-type-options"] == "nosniff"
    assert bob.get(url).status_code == 404
    assert alice.delete(f"/api/me/assets/{page['id']}").status_code == 200
    assert alice.get(url).status_code == 404


def test_guests_cannot_install_programs_on_the_host(stack):
    control, base, _ = stack
    from app.main import settings
    host = host_client(base)
    alice, _ = user_client(control, base, "mcpA")
    bob, _ = user_client(control, base, "mcpB")
    fake = str(Path(__file__).resolve().parent / "fake_mcp_server.py")
    body = {"name": "fakeA", "command": sys.executable, "args": [fake]}
    settings.update({"users_can_add_mcp": False})
    assert alice.post("/api/me/mcp", json=body).status_code == 403
    settings.update({"users_can_add_mcp": True})
    try:
        assert alice.post("/api/me/mcp", json=body).status_code == 403
        assert not [i for i in bob.get("/api/me/collective").json()["items"] if i["ref"] == "fakeA"]
        assert not [i for i in host.get("/api/me/collective").json()["items"] if i["ref"] == "fakeA"]
    finally:
        settings.data.pop("users_can_add_mcp", None)


def test_guest_mcp_never_gets_the_hosts_secrets(monkeypatch):
    from app.mcp_client import SECRET_ENV
    assert SECRET_ENV.search("ANTHROPIC_API_KEY") and SECRET_ENV.search("CONTROL_TOKEN") and not SECRET_ENV.search("PATH")


def test_two_people_at_once_and_each_keeps_their_chat(stack):
    control, base, ws_base = stack
    alice, alice_id = user_client(control, base, "bothA")
    bob, _ = user_client(control, base, "bothB")
    from app.gateway.base import Completion
    from app.main import agent
    real = agent.gateway.complete
    running, peak = [0], [0]

    async def slow(tier, messages, tools, telemetry):
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        await asyncio.sleep(0.3)
        running[0] -= 1
        return Completion(content="reply", provider="test", model="test", thinking="reasoned about it")
    agent.gateway.complete = slow

    async def one(client, text):
        ws = await open_ws(client, ws_base, "canvas", "/ws/canvas")
        await ws.recv()
        await ws.send(json.dumps({"type": "chat", "text": text}))
        thinking = await next_where(ws, lambda m: m.get("type") == "thinking")
        reply = await next_where(ws, lambda m: m.get("type") == "chat" and m.get("role") == "assistant")
        await next_where(ws, is_idle)
        await ws.close()
        return thinking, reply

    async def run():
        return await asyncio.gather(one(alice, "from alice"), one(bob, "from bob"))
    try:
        (thinking, reply), _ = asyncio.run(run())
    finally:
        agent.gateway.complete = real
    assert peak[0] == 2, "both people's requests run at the same time"
    assert thinking["text"] == "reasoned about it" and reply["thinking"] == "reasoned about it"
    saved = agent.chats.book(alice_id).messages()
    assert [m["content"] for m in saved] == ["from alice", "reply"] and saved[-1]["thinking"] == "reasoned about it"
    assert "hello" not in str(saved)


def test_user_has_a_private_canvas(stack):
    control, base, ws_base = stack
    alice, alice_id = user_client(control, base, "canvasA")
    from app.main import canvas_of, workspace
    host_state = json.dumps(workspace.snapshot().get("state"), sort_keys=True)

    async def run():
        ws = await open_ws(alice, ws_base, "canvas", "/ws/canvas")
        hello = json.loads(await ws.recv())
        assert hello["canvas"]["tool"] is None and "snapshot" not in hello
        await ws.send(json.dumps({"type": "load_tool", "tool_id": "sample-notes"}))
        loaded = await next_where(ws, lambda m: m.get("type") == "tool_loaded")
        await ws.send(json.dumps({"type": "tool_ready", "tool_id": "sample-notes", "manifest": {"name": "Notes"}, "state": {"a": 1}}))
        await next_where(ws, lambda m: m.get("type") == "sync")
        await ws.send(json.dumps({"type": "human_patch", "patch": {"a": 2}}))
        patch = await next_where(ws, lambda m: m.get("type") == "patch")
        await ws.close()
        return loaded, patch
    loaded, patch = asyncio.run(run())
    assert loaded["snapshot"]["tool"]["id"] == "sample-notes" and patch["patch"] == {"a": 2}
    assert canvas_of(alice_id).workspace.state == {"a": 2}
    assert json.dumps(workspace.snapshot().get("state"), sort_keys=True) == host_state


def test_stopping_a_user_never_stops_the_host_and_plan_flow(stack):
    control, base, ws_base = stack
    alice, alice_id = user_client(control, base, "planA")
    from app.gateway.base import Completion
    from app.main import agent
    real = agent.gateway.complete
    asked = []

    async def scripted(tier, messages, tools, telemetry):
        asked.append(messages)
        if "numbered list" in messages[0]["content"]:
            return Completion(content="1. First thing\n2. Second thing", provider="test", model="test")
        return Completion(content="All done.", provider="test", model="test")
    agent.gateway.complete = scripted
    agent.prefs.update(alice_id, {"plan": True})

    async def run():
        ws = await open_ws(alice, ws_base, "canvas", "/ws/canvas")
        await ws.recv()
        await ws.send(json.dumps({"type": "chat", "text": "plan and write me a long report"}))
        plan = await next_where(ws, lambda m: m.get("type") == "plan_request")
        assert len(asked) == 1
        await ws.send(json.dumps({"type": "chat", "text": "continue"}))
        waiting = await next_where(ws, lambda m: m.get("type") == "error")
        assert "still running" in waiting["error"] and len(asked) == 1
        await ws.send(json.dumps({"type": "plan_response", "id": plan["id"], "approved": True, "steps": ["Only this step"]}))
        await next_where(ws, lambda m: m.get("type") == "chat" and m.get("role") == "assistant")
        await next_where(ws, is_idle)
        await ws.send(json.dumps({"type": "chat", "text": "plan and write another report"}))
        plan = await next_where(ws, lambda m: m.get("type") == "plan_request")
        await ws.send(json.dumps({"type": "plan_response", "id": plan["id"], "approved": False}))
        notice = await next_where(ws, lambda m: m.get("type") == "chat" and m.get("role") == "notice")
        await next_where(ws, is_idle)
        await ws.close()
        return notice
    try:
        notice = asyncio.run(run())
    finally:
        agent.gateway.complete = real
        agent.prefs.update(alice_id, {"plan": False})
    assert "cancelled" in notice["text"].lower()
    assert any("Only this step" in str(m) for messages in asked for m in messages), "the edited plan is what runs"


def test_phone_answers_a_website_question_before_planning(stack):
    control, base, ws_base = stack
    alice, alice_id = user_client(control, base, "questionA")
    bob, _ = user_client(control, base, "questionB")
    from app.gateway.base import Completion, reply_stream
    from app.gateway.router import planned_thinking, thinking_for_turn
    from app.main import agent

    options = ["Business", "Portfolio", "Product", "Blog", "Event", "Club"]
    calls = []
    real = agent.gateway.complete

    async def model(tier, messages, tools, telemetry):
        calls.append((messages, tools, planned_thinking.get(), thinking_for_turn.get(), reply_stream.get().reasoning_budget))
        if len(calls) == 1:
            return Completion(content=json.dumps({"question": "Who is the site for?", "options": options}),
                              thinking="The audience determines the content.")
        return Completion(content="1. Write the club site\n2. Test the site")

    async def run():
        async with await open_ws(alice, ws_base, "canvas", "/ws/canvas") as a, await open_ws(bob, ws_base, "canvas", "/ws/canvas") as b:
            await a.recv()
            await b.recv()
            await a.send(json.dumps({"type": "chat", "text": "Make me a website. And make it in HTML.",
                                     "thinking": "high", "plan": True}))
            question = await next_where(a, lambda m: m.get("type") == "question_request", timeout=8)
            assert question["actor_id"] == alice_id
            assert [o["label"] for o in question["options"]] == options
            assert len(calls) == 1 and calls[0][1:] == ([], True, "high", 224)
            async with await open_ws(alice, ws_base, "canvas", "/ws/canvas") as another:
                hello = json.loads(await another.recv())
                assert [q["id"] for q in hello["questions"]] == [question["id"]]
                assert hello["history"][-1]["thinking"] == "The audience determines the content."
                response = {"type": "question_response", "id": question["id"], "choice": 5}
                await b.send(json.dumps(response))
                await next_where(b, lambda m: "answer wasn't accepted" in m.get("text", ""), timeout=8)
                await a.send(json.dumps({**response, "id": "old-question"}))
                await next_where(a, lambda m: "answer wasn't accepted" in m.get("text", ""), timeout=8)
                assert len(calls) == 1
                await another.send(json.dumps(response))
                plan = await next_where(a, lambda m: m.get("type") == "plan_request", timeout=8)
                assert len(calls) == 2 and calls[1][0][-1] == {"role": "user", "content": "Club"}
                assert calls[1][-1] is None
                await a.send(json.dumps({"type": "plan_response", "id": plan["id"], "approved": False}))
                await next_where(a, is_idle, timeout=8)

    agent.gateway.complete = model
    try:
        asyncio.run(run())
    finally:
        agent.gateway.complete = real


def test_phone_page_has_what_the_hub_script_needs(stack):
    _, base, _ = stack
    html = httpx.get(f"{base}/mobile").text
    script = httpx.get(f"{base}/static/mobile_hub.js").text
    missing = [name for name in set(re.findall(r'\$\("([\w-]+)"\)', script)) if f'id="{name}"' not in html]
    assert not missing, missing
    time.sleep(0)


def test_regular_phone_user_cannot_operate_windows_apps(stack):
    control, base, ws_base = stack
    guest, _ = user_client(control, base, "guestsafe")
    assert guest.post("/api/stop", json={}).status_code == 403
    assert guest.post("/api/ws-ticket", json={"role": "mobile", "device_id": "guest-fixture"}).status_code == 403
    assert guest.get("/api/me/tools/sample-blender/html").status_code == 404
    assert guest.get("/api/me/tools/sample-code/html").status_code == 200

    async def chat():
        ws = await open_ws(guest, ws_base, "canvas", "/ws/canvas")
        try:
            await ws.recv()
            await ws.send(json.dumps({"type":"chat","text":"Use computer use to open YouTube on the laptop."}))
            reply = await asyncio.wait_for(next_where(ws, lambda m: m.get("type") == "chat" and m.get("role") == "assistant"), 10)
            assert "can't use the host's screen, apps or files" in reply["text"]
        finally:
            await ws.close()
    asyncio.run(chat())

