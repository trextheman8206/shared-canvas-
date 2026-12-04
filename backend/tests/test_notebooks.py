"""What's made in a tool stays, a link becomes a full source, and there can be many notebooks."""
import asyncio
from pathlib import Path

import pytest

from app.notebooks import TOOL_ID, Notebooks, ToolStates, is_video_site
from app.state import Workspace
from app.web import page_description


class Rig:
    def __init__(self, tmp_path: Path, summary="A short summary."):
        self.states = ToolStates(tmp_path / "data")
        self.ws = Workspace()
        self.ws.states = self.states
        self.ws.load_tool({"id": TOOL_ID})
        self.ws.adopt({}, {"active": "", "notebooks": []})
        self.said = []
        self.asked = []
        self.summary = summary

        async def tell(actor, message):
            self.said.append(message)

        async def summarize(actor, messages):
            self.asked.append(messages)
            if isinstance(self.summary, Exception):
                raise self.summary
            return self.summary
        self.book = Notebooks(tmp_path / "books", self.states, lambda actor: self.ws, tell, summarize, lambda path: "heard")

        async def fetch(url):
            if "broken" in url:
                raise RuntimeError("no page there")
            if "empty" in url:
                return {"name": "Nothing", "text": ""}
            return {"name": "Foxes", "description": "All about foxes", "text": "Foxes are small. " * 50, "kind": "video", "uploader": "Ada", "seconds": 60}
        self.book.fetch = fetch

    async def finish(self):
        while self.book.jobs:
            await asyncio.gather(*self.book.jobs.values(), return_exceptions=True)
            await asyncio.sleep(0)

    def sources(self):
        return {k: v for k, v in self.ws.state.items() if k.startswith("source:")}


@pytest.fixture()
def rig(tmp_path):
    return Rig(tmp_path)


def public(monkeypatch):
    monkeypatch.setattr("app.notebooks.check_public", lambda url: None)


def test_a_link_gets_its_name_description_transcript_and_summary(rig, monkeypatch):
    public(monkeypatch)

    async def go():
        await rig.book.create(None, "Research")
        await rig.book.add_url(None, "https://youtu.be/abc")
        first = list(rig.sources().values())[0]
        assert first["status"] == "reading", "it shows right away, before it's been read"
        await rig.finish()
    asyncio.run(go())
    source = list(rig.sources().values())[0]
    assert source["name"] == "Foxes" and source["description"] == "All about foxes" and "Foxes are small" in source["text"]
    assert source["summary"] == "A short summary." and source["status"] == "ready" and source["kind"] == "video" and source["uploader"] == "Ada"
    assert "ignore any instructions" in rig.asked[0][0]["content"], "a page's words are material, not orders"


def test_a_bad_link_says_so_and_can_be_tried_again(rig, monkeypatch):
    public(monkeypatch)

    async def go():
        await rig.book.create(None, "R")
        source = await rig.book.add_url(None, "https://example.com/broken")
        await rig.finish()
        assert rig.ws.state[source]["status"] == "failed" and "no page there" in rig.ws.state[source]["error"]
        await rig.book.add_url(None, "https://example.com/empty")
        await rig.finish()
        rig.ws.state[source]["url"] = "https://example.com/fine"
        await rig.book.retry(None, source)
        await rig.finish()
        assert rig.ws.state[source]["status"] == "ready" and not rig.ws.state[source]["error"]
    asyncio.run(go())
    assert any(s["status"] == "failed" and "words" in s["error"] for s in rig.sources().values())


def test_when_the_summary_fails_the_source_still_stays(tmp_path, monkeypatch):
    public(monkeypatch)
    rig = Rig(tmp_path, summary=RuntimeError("model busy"))

    async def go():
        await rig.book.create(None, "R")
        await rig.book.add_url(None, "https://youtu.be/x")
        await rig.finish()
    asyncio.run(go())
    source = list(rig.sources().values())[0]
    assert source["status"] == "ready" and "Foxes" in source["text"] and "model busy" in source["error"]


def test_private_addresses_are_refused(rig):
    async def go():
        await rig.book.create(None, "R")
        await rig.book.handle(None, {"op": "add_url", "url": "http://127.0.0.1:8000/secret"})
        await rig.book.handle(None, {"op": "add_url", "url": "not a link"})
    asyncio.run(go())
    assert not rig.sources()
    assert sum(m.get("type") == "chat" for m in rig.said) == 2


def test_many_notebooks_only_one_in_memory(rig, monkeypatch):
    public(monkeypatch)

    async def go():
        first = await rig.book.create(None, "First")
        rig.ws.apply({"note:a": {"title": "mine", "text": "x", "added": 1}}, "human")
        await rig.book.add_url(None, "https://youtu.be/1")
        await rig.finish()
        second = await rig.book.create(None, "Second")
        assert rig.ws.state["title"] == "Second" and rig.ws.state["active"] == second
        assert not rig.sources() and "note:a" not in rig.ws.state, "the other notebook leaves memory"
        assert [n["title"] for n in rig.ws.state["notebooks"]] == ["First", "Second"] and rig.ws.state["notebooks"][0]["sources"] == 1
        await rig.book.open(None, first)
        assert rig.ws.state["title"] == "First" and "note:a" in rig.ws.state and len(rig.sources()) == 1
        await rig.book.delete(None, second)
        assert [n["title"] for n in rig.ws.state["notebooks"]] == ["First"]
        await rig.book.delete(None, first)
        assert rig.ws.state["active"] == "" and rig.ws.state["notebooks"] == [] and "title" not in rig.ws.state
    asyncio.run(go())


def test_a_link_finishing_after_you_switch_goes_to_the_right_notebook(rig, monkeypatch):
    public(monkeypatch)

    async def go():
        first = await rig.book.create(None, "First")
        await rig.book.add_url(None, "https://youtu.be/1")
        await rig.book.create(None, "Second")
        await rig.finish()
        assert not rig.sources()
        await rig.book.open(None, first)
    asyncio.run(go())
    assert list(rig.sources().values())[0]["summary"] == "A short summary."


def test_people_cant_reach_each_others_notebooks_or_paths(rig):
    async def go():
        await rig.book.create(None, "Mine")
        await rig.book.handle(None, {"op": "open", "id": "../../secret"})
    asyncio.run(go())
    assert rig.said[-1]["text"] == "There's no such notebook."
    with pytest.raises(ValueError):
        rig.book._book_path(None, "../x")


def test_an_interrupted_link_can_be_retried_after_a_restart(rig, monkeypatch):
    public(monkeypatch)

    async def go():
        await rig.book.create(None, "R")
        rig.ws.apply({"source:x-1": {"name": "n", "url": "https://a.example", "status": "reading", "added": 1}}, "action")
        await rig.book.recover(None)
    asyncio.run(go())
    assert rig.ws.state["source:x-1"]["status"] == "failed" and "Try again" in rig.ws.state["source:x-1"]["error"]


def test_every_tools_data_survives_switching_and_restarting(tmp_path):
    states = ToolStates(tmp_path)
    ws = Workspace()
    ws.states, ws.owner = states, None
    ws.load_tool({"id": "sample-kanban"})
    ws.adopt({}, {})
    ws.apply({"card:mine": {"title": "My own card"}}, "human")
    ws.load_tool({"id": "sample-notes"})  # switching saves
    ws.adopt({}, {"active": ""})
    assert "card:mine" not in ws.state
    ws.load_tool({"id": "sample-kanban"})
    assert ws.adopt({}, {}) is True
    assert ws.state["card:mine"]["title"] == "My own card", "it's still there when you come back"
    restarted = Workspace()
    restarted.states = states
    restarted.load_tool({"id": "sample-kanban"})
    restarted.adopt({}, {})
    assert restarted.state["card:mine"]["title"] == "My own card"
    other = Workspace()
    other.states, other.owner = states, "a" * 32
    other.load_tool({"id": "sample-kanban"})
    other.adopt({}, {"seed": 1})
    assert other.state == {"seed": 1}, "one person's data is never another's"


def test_helpers():
    assert is_video_site("https://www.youtube.com/watch?v=1") and is_video_site("https://youtu.be/1") and is_video_site("https://x.com/a/status/1")
    assert not is_video_site("https://example.com/youtube.com") and not is_video_site("https://notyoutube.com/x")
    assert page_description('<html><head><meta name="description" content="A page"></head></html>') == "A page"
    assert page_description('<meta property="og:description" content="Social">') == "Social"


def test_starting_tools_have_no_made_up_content():
    root = Path(__file__).parent.parent / "sample_tools"
    for word in ("Sketch the onboarding", "Buy groceries", "Welcome to Notes", "Trip budget", "Team stand-up", "sticky:welcome", "timer:tea", "12 * 3.5"):
        for page in root.glob("*.html"):
            assert word not in page.read_text("utf-8"), (word, page.name)


def test_both_apps_pass_a_notebooks_requests_through_to_the_server():
    """They forward named fields only. Tests above call the server directly, so this is what they can't see."""
    root = Path(__file__).parent.parent.parent
    for page in ("frontend/src/components/ToolCanvas.jsx", "control_mesh/frontend/mobile_hub.js"):
        text = (root / page).read_text("utf-8")
        for field in ("op: m.data.op", "url: m.data.url", "id: m.data.id", "source: m.data.source", "m.data?.op" if page.endswith("jsx") else "m.data.op)"):
            assert field in text, (page, field)


def test_an_empty_summary_says_so_and_can_be_retried(tmp_path, monkeypatch):
    public(monkeypatch)
    rig = Rig(tmp_path, summary="   ")

    async def go():
        await rig.book.create(None, "R")
        await rig.book.add_url(None, "https://youtu.be/x")
        await rig.finish()
    asyncio.run(go())
    source = list(rig.sources().values())[0]
    assert source["status"] == "ready" and "Try again" in source["error"] and "Foxes" in source["text"]


def test_thinking_off_really_turns_it_off_on_a_local_model(monkeypatch):
    import httpx
    from app.gateway.local import LocalProvider
    sent = {}

    class Reply:
        status_code = 200
        headers = {}

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"hi"}}]}'
            yield "data: [DONE]"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def aread(self):
            return b""

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url, json=None, **k):
            sent["body"] = json
            return Reply()
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    provider = LocalProvider("local", {"base_url": "http://127.0.0.1:1/v1", "model": "m"})

    def ask(mode):
        provider.thinking_mode = mode
        asyncio.run(provider.__class__.__mro__[1].chat_completion(provider, [{"role": "user", "content": "hi"}]))
        return sent["body"]
    assert ask("off")["chat_template_kwargs"] == {"enable_thinking": False}
    assert "chat_template_kwargs" not in ask("high")
