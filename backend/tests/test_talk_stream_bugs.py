"""Replies appear as they're written, users stop at their daily reply tokens, and profile pictures,
bug reports and the long-task tools work end to end."""
import asyncio
import json
import sqlite3

import httpx

from app.agent import _prune_images
from app.bugs import BugBook
from app.gateway.anthropic import AnthropicProvider
from app.gateway.base import ReplyLimitReached, ReplyStream, reply_stream
from test_remote_users import host_client, next_where, open_ws, user_client

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def feed(chunks, limit=None):
    sent = []

    async def send(m):
        sent.append(m)

    async def go():
        stream = ReplyStream(send, limit, every=0)
        for chunk in chunks:
            await stream.feed(chunk)
    asyncio.run(go())
    return "".join(m["text"] for m in sent)


def test_stream_shows_only_the_reply():
    assert feed(["Hel", "lo ", "there"]) == "Hello there"
    assert feed(["<thi", "nk>secret plan</thi", "nk>The answer"]) == "The answer"
    assert feed(['{"name": "computer", "arguments": ', "{}}"]) == ""  # a tool call written as text
    assert feed(["```json\n{}"]) == ""
    assert feed(["Partly <thi"]) == "Partly "  # might be the start of a tag


def test_stream_stops_at_the_limit():
    try:
        feed(["word " * 100], limit=10)
    except ReplyLimitReached as e:
        assert len(e.text) == 40
    else:
        raise AssertionError("should have stopped")


def test_anthropic_reads_the_stream(monkeypatch):
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 11}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hmm"}},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "text"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hi "}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "you"}},
        {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "t1", "name": "remember"}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"text":'}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '"x"}'}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 7}},
    ]
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    seen = {}

    def reply(request):
        seen["stream"] = json.loads(request.content).get("stream")
        return httpx.Response(200, text=body)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(reply)))
    provider = AnthropicProvider("anthropic", {"model": "claude-haiku-5-5", "api_key": "k"})
    recorded = []
    provider.budget = type("B", (), {"reserve": lambda s, m, i, o: (o, None), "record": lambda s, m, u: recorded.append(u), "release": lambda s, h: None})()
    shown = []

    async def send(m):
        shown.append(m["text"])

    async def go():
        reply_stream.set(ReplyStream(send, every=0))
        return await provider.chat_completion([{"role": "user", "content": "hi"}])
    result = asyncio.run(go())
    assert seen["stream"] is True and "".join(shown) == "Hi you"
    assert result.content == "Hi you" and result.thinking == "hmm"
    assert result.tool_calls[0].name == "remember" and result.tool_calls[0].arguments == {"text": "x"}
    assert recorded == [{"input_tokens": 11, "output_tokens": 7}]


def test_old_tool_results_shrink_but_new_ones_stay():
    transcript = [{"role": "tool", "content": "x" * 1000} for _ in range(40)]
    pruned = _prune_images(transcript)
    assert len(pruned[0]["content"]) < 500 and len(pruned[-1]["content"]) == 1000


def test_base_limit_moves_old_accounts_once(tmp_path):
    from backend.accounts import AccountStore
    path = tmp_path / "u.sqlite3"
    store = AccountStore(path)
    fresh = store.create_account("fresh1", "password123")
    assert fresh["daily_limit"] == 2000
    other = store.create_account("custom", "password123")

    def sql(*statements):
        db = sqlite3.connect(path)
        for statement in statements:
            db.execute(*statement)
        db.commit()
        db.close()
    sql(("PRAGMA user_version=0",), ("UPDATE users SET daily_limit=20000 WHERE user_id=?", (fresh["user_id"],)),
        ("UPDATE users SET daily_limit=7777 WHERE user_id=?", (other["user_id"],)))
    store = AccountStore(path)
    assert store.get_user(fresh["user_id"])["daily_limit"] == 2000
    assert store.get_user(other["user_id"])["daily_limit"] == 7777, "a limit the host chose stays"
    sql(("UPDATE users SET daily_limit=20000 WHERE user_id=?", (fresh["user_id"],)))
    assert AccountStore(path).get_user(fresh["user_id"])["daily_limit"] == 20000, "raised by the host later: kept"


def test_user_sees_the_stream_and_stops_at_the_limit(stack):
    control, base, ws_base = stack
    host = host_client(base)
    user, user_id = user_client(control, base, "streamy")
    assert host.post(f"/api/admin/users/{user_id}", json={"action": "quota", "amount": 12}).status_code == 200

    async def talk():
        ws = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        await ws.recv()
        # A user can't give themselves more: this is overwritten by the control server.
        await ws.send(json.dumps({"type": "chat", "text": "tell me something", "reply_limit": 99999}))
        delta = await next_where(ws, lambda m: m.get("type") == "chat_delta" and m.get("text"), timeout=20)
        reply = await next_where(ws, lambda m: m.get("type") == "chat" and m.get("role") == "assistant", timeout=20)
        status = await next_where(ws, lambda m: m.get("type") == "agent_status" and m.get("status") == "idle", timeout=20)
        await ws.send(json.dumps({"type": "chat", "text": "and again"}))
        refused = await next_where(ws, lambda m: m.get("type") == "error", timeout=20)
        await ws.close()
        return delta, reply, status, refused
    delta, reply, status, refused = asyncio.run(talk())
    assert delta["actor_id"] == user_id
    assert "reply tokens for today" in reply["text"] and len(reply["text"].split("(That")[0]) <= 50
    assert status["usage"]["remaining_tokens"] == 0
    assert "reply tokens" in refused["error"]


def test_profile_picture(stack):
    control, base, _ = stack
    user, _ = user_client(control, base, "picky")
    assert user.get("/api/me/prefs").json()["avatar"] == 0
    assert user.get("/api/me/avatar").status_code == 404
    bad = user.post("/api/me/avatar", files={"file": ("x.png", b"<html><script>alert(1)</script>", "image/png")})
    assert bad.status_code == 400, "judged by its bytes, not its name"
    assert user.post("/api/me/avatar", files={"file": ("big.png", PNG + b"0" * (3 * 1024 * 1024), "image/png")}).status_code == 413
    assert user.post("/api/me/avatar", files={"file": ("me.png", PNG, "image/png")}).json()["avatar"] > 0
    got = user.get("/api/me/avatar")
    assert got.content == PNG and got.headers["content-type"] == "image/png" and got.headers["x-content-type-options"] == "nosniff"
    other, _ = user_client(control, base, "other1")
    assert other.get("/api/me/avatar").status_code == 404, "pictures are per person"
    assert user.delete("/api/me/avatar").json()["avatar"] == 0


def test_bug_reports_only_the_host_can_act(stack):
    control, base, _ = stack
    host = host_client(base)
    user, user_id = user_client(control, base, "buggy")
    assert user.post("/api/me/bugs", json={"text": "x"}).status_code == 400
    bug = user.post("/api/me/bugs?reporter=theHost", json={"text": "The timer won't start", "where": "phone", "errors": ["boom"]}).json()
    assert bug["reporter"].startswith("buggy") and bug["actor"] == user_id, "who reported it comes from the sign-in"
    assert bug["status"] == "new", "reporting alone starts nothing"
    assert [b["id"] for b in user.get("/api/me/bugs").json()["bugs"]] == [bug["id"]]
    other, _ = user_client(control, base, "buggy2")
    assert other.get("/api/me/bugs").json()["bugs"] == [], "users only see their own"
    assert any(b["id"] == bug["id"] for b in host.get("/api/me/bugs").json()["bugs"])
    for call in (user.post(f"/api/me/bugs/{bug['id']}/fix"), user.post(f"/api/me/bugs/{bug['id']}", json={"status": "fixed"}),
                 user.delete(f"/api/me/bugs/{bug['id']}")):
        assert call.status_code == 403
    out = host.post(f"/api/me/bugs/{bug['id']}/fix").json()
    assert out["started"] is False and "Computer control" in out["needs"], "computer control is off in tests"
    assert host.post(f"/api/me/bugs/{bug['id']}", json={"status": "fixed"}).json()["status"] == "fixed"
    assert host.post(f"/api/me/bugs/{bug['id']}", json={"status": "nonsense"}).status_code == 400
    assert host.delete(f"/api/me/bugs/{bug['id']}").json() == {"ok": True}


def test_daily_cap_on_reports(tmp_path):
    book = BugBook(tmp_path / "bugs.json")
    for i in range(10):
        book.add("a" * 32, "sam", f"problem {i}")
    try:
        book.add("a" * 32, "sam", "one more")
    except ValueError as e:
        assert "10 bugs" in str(e)
    else:
        raise AssertionError("should be capped")
    book.add(None, "", "the host isn't capped")
    assert len(BugBook(tmp_path / "bugs.json").list(None)) == 11


def test_ask_user_pauses_for_the_answer():
    from test_new_features import scripted_turn
    from app.gateway import Completion, ToolCall
    calls = [ToolCall("a", "ask_user", {"question": "Which file do you mean?"})]
    captured = {}

    def answer(agent):
        async def later():
            while not agent.questions_for(None):
                await asyncio.sleep(0.01)
            captured["asked"] = True
            assert agent.answer_question(None, text="the blue one")
        return later()
    actions, looks, inputs, chats = scripted_turn([Completion(tool_calls=calls), Completion("Thanks, using the blue one.")],
                                                  "click the file on my screen", during=answer)
    assert captured["asked"] and chats == ["Which file do you mean?", "Thanks, using the blue one."]
    assert json.loads(inputs[1][-1]["content"]) == {"ok": True, "answer": "the blue one"}


def test_notes_stay_in_the_prompt():
    from test_new_features import scripted_turn
    from app.gateway import Completion, ToolCall
    calls = [ToolCall("a", "task_notes", {"notes": "must use the 2019 report"})]
    _, _, inputs, _ = scripted_turn([Completion(tool_calls=calls), Completion("Done.")], "click the file on my screen")
    assert "must use the 2019 report" in inputs[1][0]["content"]
    assert "Done means checked" in inputs[0][0]["content"]
