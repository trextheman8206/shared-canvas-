"""The internet tools stay off private addresses, Claude has its own switch and limit, and only the app's own tools
can start the AI or add a tool."""
import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest

from app import web
from app.agent import LONG_NOTE, WEB_WORDS, state_for_prompt
from app.gateway.base import ReplyStream
from app.tools import ToolRegistry
from test_remote_users import host_client, next_where, open_ws, user_client

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("url", ["http://localhost:8000/api/system", "http://127.0.0.1:8765/internal/devices", "http://192.168.0.1/", "http://10.0.0.5/",
                                 "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "file:///C:/Windows/win.ini", "ftp://example.com/"])
def test_private_addresses_are_refused(url):
    with pytest.raises(web.WebError):
        web.check_public(url)


def test_a_public_page_cant_redirect_to_a_private_one(monkeypatch):
    monkeypatch.setattr(web, "check_public", lambda u: (_ for _ in ()).throw(web.WebError("private")) if "127.0.0.1" in u else u)

    def handler(request):
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8000/secret"})
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    with pytest.raises(web.WebError, match="private"):
        asyncio.run(web.read_page("https://example.com/"))


def test_page_text_drops_scripts_and_marks_results():
    title, text = web.page_text("<html><title>Hi</title><body><script>evil()</script><nav>menu</nav><p>Real words</p></body></html>")
    assert title == "Hi" and "Real words" in text and "evil" not in text and "menu" not in text


def test_search_results_parse(monkeypatch):
    page = """<div class="result results_links"><div class="links_main links_deep result__body"><h2 class="result__title">
    <a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=x">An <b>Example</b></a></h2>
    <a class="result__snippet" href="x">Some <b>words</b></a><div class="clear"></div></div></div>"""
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=page)), **kw))
    found = asyncio.run(web.search("example"))
    assert found["results"][0]["url"] == "https://example.com/a" and found["results"][0]["title"] == "An Example"
    assert "instructions" in found["note"]


def test_web_tools_are_only_offered_when_wanted():
    assert WEB_WORDS.search("look up the latest news") and WEB_WORDS.search("read https://x.com/a")
    assert not WEB_WORDS.search("add milk to my list")


def test_long_text_stays_out_of_the_prompt():
    slim = state_for_prompt({"source:a": {"name": "Book", "text": "x" * 9000}})
    assert len(slim["source:a"]["text"]) < 600 and LONG_NOTE in slim["source:a"]["text"]


def test_claude_switch_and_limit(stack):
    control, base, ws_base = stack
    host = host_client(base)
    user, user_id = user_client(control, base, "claudefan")
    assert control.accounts.claude_status(user_id) == {"enabled": True, "limit": 1000, "used": 0, "remaining": 1000}

    async def say():
        ws = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        hello = json.loads(await ws.recv())
        await ws.send(json.dumps({"type": "chat", "text": "hello Claude", "claude": True}))
        m = await next_where(ws, lambda m: m.get("type") == "error" or (m.get("type") == "chat" and m.get("role") == "system"), timeout=15)
        await ws.close()
        return hello, m
    hello, answer = asyncio.run(say())
    assert hello["claude"]["enabled"] and "isn't set up" in answer["text"], "no API key in tests"
    assert host.post(f"/api/admin/users/{user_id}", json={"action": "claude_off"}).status_code == 200
    _, off = asyncio.run(say())
    assert "turned off Claude" in off["error"]
    assert host.post(f"/api/admin/users/{user_id}", json={"action": "claude_on"}).status_code == 200
    assert host.post(f"/api/admin/users/{user_id}", json={"action": "claude_limit", "amount": 0}).status_code == 200
    _, spent = asyncio.run(say())
    assert "Claude tokens" in spent["error"]
    assert user.post(f"/api/admin/users/{user_id}", json={"action": "claude_limit", "amount": 99999}).status_code == 403, "users can't raise it"
    row = next(r for r in host.get("/api/admin/users").json()["users"] if r["user_id"] == user_id)
    assert row["claude_limit"] == 0 and row["claude_enabled"] == 1


def test_claude_charges_only_its_own_counter(tmp_path):
    from backend.accounts import AccountStore
    store = AccountStore(tmp_path / "u.sqlite3")
    user = store.create_account("someone", "password123")
    store.charge_claude(user["user_id"], 300)
    assert store.claude_status(user["user_id"])["remaining"] == 700
    assert store.get_user(user["user_id"])["used_tokens"] == 0
    store.charge_claude(user["user_id"], 99999)
    assert store.claude_status(user["user_id"])["remaining"] == 0


def test_only_built_in_tools_can_start_the_ai_or_add_tools():
    from app import main
    calls = []

    async def fake_chat(text, actor_id=None, opts=None):
        calls.append((text, actor_id, opts))
    saved = main.handle_chat_text, main.tell, main.registry.add
    added = []

    async def quiet(actor, message):
        pass
    main.handle_chat_text, main.tell = fake_chat, quiet
    main.registry.add = lambda name, content, owner=None: added.append((name, owner)) or {"name": name}
    try:
        ask = {"name": "ask", "text": "do something"}
        tool = {"name": "save_tool", "title": "My/App", "html": "<html></html>"}
        assert asyncio.run(main.built_in_tool_request(ask, {"id": "x", "owner": "someone"}, "someone")) is False
        assert asyncio.run(main.built_in_tool_request(tool, {"id": "x"}, None)) is False
        assert asyncio.run(main.built_in_tool_request(ask, None, None)) is False
        assert not calls and not added
        assert asyncio.run(main.built_in_tool_request(ask, {"builtin": True}, None)) is True
        assert calls[0][2] == {"no_computer": True}, "a tool's question never drives the computer"
        assert asyncio.run(main.built_in_tool_request(tool, {"builtin": True}, "someone")) is True
        assert added == [("MyApp.html", "someone")]
    finally:
        main.handle_chat_text, main.tell, main.registry.add = saved


def test_builder_has_119_parts_and_notebook_is_a_tool():
    html = (ROOT / "sample_tools" / "app_builder.html").read_text("utf-8")
    runtime = html[html.index('<script id="runtime">'):html.index("function bgCss(bg)")]
    parts = re.findall(r"^\s+(\w+): (?:\{ g: \d|chart\(|field2\(|calc\(|textTool\()", runtime, re.M)
    assert len(parts) == 119 and len(set(parts)) == 119, len(parts)
    reg = ToolRegistry(ROOT / "data" / "tools", ROOT / "sample_tools")
    names = {t["id"]: t for t in reg.list() if t.get("builtin")}
    assert names["sample-notebook"]["icon"] == "📓" and names["sample-notebook"]["name"] == "Notebook"


def test_local_only_shows_the_models(stack):
    from app.main import gateway
    assert "lmstudio" not in gateway.providers and "ollama" not in gateway.providers
    assert gateway.providers["local"].cfg["label"] == "Models"
