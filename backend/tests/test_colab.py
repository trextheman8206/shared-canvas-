"""Google Colab provider, end to end against a labeled stand-in runtime (Sorrel/tests/fake_colab_runtime.py).

The stand-in speaks Google's Colab runtime API shape and a Jupyter kernel channel; real Sorrel serve code runs in it on
a micro model with random in-memory weights. What this proves: sign-in token refresh, runtime create/wait/get, the
proxy-token header and its refresh, one reused app-owned kernel, the fixed sorrel_call entry, streaming, picker
discovery, a lost runtime -> Session ended -> Reconnect reloading the same pinned revision, at-most-once tool actions
across a retry, and that the desktop refuses any Hugging Face download. What it can't prove: real Google, GPU, Hub.
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from app import colab
from app.gateway import colab as colab_provider
from app.gateway.base import ProviderError

SORREL = Path(__file__).resolve().parents[2] / "Sorrel"
SORREL_PY = Path(__file__).resolve().parents[2] / "TritMind" / ".venv" / "Scripts" / "python.exe"
REV = "0123456789abcdef0123456789abcdef01234567"
TOOLS = [{"name": "invoke_action", "description": "", "parameters": {"type": "object", "properties": {
    "name": {"type": "string", "enum": ["add_timer", "start", "pause"]}, "args": {"type": "object"}}}},
         {"name": "open_canvas_tool", "description": "", "parameters": {"type": "object", "properties": {"tool": {"type": "string"}}}}]


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def runtime():
    if not SORREL_PY.exists():
        pytest.skip("needs the TritMind venv (PyTorch) to run the stand-in runtime")
    port = _port()
    proc = subprocess.Popen([str(SORREL_PY), str(SORREL / "tests" / "fake_colab_runtime.py"), str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            httpx.get(base + "/test/state", timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        proc.kill()
        raise RuntimeError(proc.stderr.read().decode()[-2000:])
    yield base
    proc.kill()


@pytest.fixture()
def session(runtime, tmp_path, monkeypatch):
    monkeypatch.setattr(colab, "API", runtime)
    monkeypatch.setattr(colab, "TOKEN_URL", runtime + "/token")
    monkeypatch.setattr(colab, "API_HOSTS", {"127.0.0.1"})
    s = colab.ColabSession(tmp_path)
    s.creds.save(client={"client_id": "fixture.apps.googleusercontent.com", "client_secret": "fixture-secret"},
                 refresh="fixture-refresh", hf_read="hf_fixturereadtokenfixturereadtoken", account="me@example.com")
    s.state = "connect"
    s.releases.add({"repo": "me/sorrel", "revision": REV, "variant": "sorrel-tiny-scratch", "label": "Sorrel Tiny (from scratch)"})
    monkeypatch.setattr(colab, "SESSION", s)
    colab_provider.LEDGER.done.clear()
    return s


def _state(runtime):
    return httpx.get(runtime + "/test/state").json()


def test_connect_chat_lost_runtime_reconnect_and_single_tool_action(session, runtime):
    async def go():
        p = colab_provider.ColabProvider("colab", {"model": "", "discovery": "colab"})
        assert p.available()[0] is False
        await session.connect(f"sorrel-tiny-scratch@{REV}")
        assert session.state == "ready" and session.loaded["revision"] == REV
        assert session.gpu["name"].startswith("FIXTURE")
        st = _state(runtime)
        assert st["loads"][-1] == {"repo": "me/sorrel", "revision": REV, "variant": "sorrel-tiny-scratch", "had_token": True}
        assert len(st["sessions"]) == 1  # one app-owned kernel

        # first and second messages reuse the one loaded model
        r1 = await p.chat_completion([{"role": "system", "content": "app prompt"}, {"role": "user", "content": "hi"}], TOOLS)
        r2 = await p.chat_completion([{"role": "user", "content": "hi"}, {"role": "assistant", "content": r1.content},
                                      {"role": "user", "content": "thanks"}], TOOLS)
        assert r1.provider == "colab" and isinstance(r2.content, str)
        assert len(session.latency) == 2 and _state(runtime)["loads"].__len__() == 1

        # a request to act becomes the app's built-in stopwatch action
        convo = [{"role": "user", "content": "please start my stopwatch"}]
        act = await p.chat_completion(convo, TOOLS)
        assert [(c.name, c.arguments) for c in act.tool_calls] == [("invoke_action", {"name": "add_timer", "args": {"kind": "stopwatch", "start": True}})]

        # the runtime ends: the next message fails visibly, the session says so, nothing is lost on our side
        httpx.post(runtime + "/test/kill")
        with pytest.raises(ProviderError):
            await p.chat_completion([{"role": "user", "content": "are you there?"}], TOOLS)
        assert session.state == "session_ended" and session.describe()["label"] == "Session ended"

        # reconnect: a fresh runtime, the same pinned private revision
        await session.connect()
        assert session.state == "ready" and session.loaded["revision"] == REV
        st = _state(runtime)
        assert st["events"].count("create") == 2 and st["loads"][-1]["revision"] == REV

        # retrying the same turn must not perform the tool action a second time
        again = await p.chat_completion(convo, TOOLS)
        assert again.tool_calls == [] and "already done" in again.content

        # the short-lived proxy token nearing expiry is a refresh (runtimes.get), not a lost runtime
        creates = _state(runtime)["events"].count("create")
        session.token_expires = time.time()
        ok = await p.chat_completion([{"role": "user", "content": "still there?"}], TOOLS)
        assert session.token_refreshes == 1 and session.state == "ready" and isinstance(ok.content, str)
        assert _state(runtime)["events"].count("create") == creates

    asyncio.run(go())


def test_desktop_refuses_hub_downloads(session):
    async def go():
        async with colab._client() as http:
            with pytest.raises(colab.ColabError):
                await http.get("https://huggingface.co/me/sorrel/resolve/main/model.safetensors")
    asyncio.run(go())
    assert any(b.startswith("huggingface.co/me/sorrel/resolve") for b in colab.GUARD.blocked)


def test_guard_allows_model_metadata_but_no_files():
    import httpx as _httpx

    async def check(method, url):
        try:
            await colab.GUARD.request(_httpx.Request(method, url))
            return True
        except colab.ColabError:
            return False

    async def go():
        assert await check("GET", "https://huggingface.co/api/models/Qwen/Qwen3-8B")
        assert await check("GET", "https://huggingface.co/api/models?search=qwen")
        for blocked in ("https://huggingface.co/Qwen/Qwen3-8B/resolve/main/model.safetensors",
                        "https://huggingface.co/api/models/Qwen/Qwen3-8B/tree/main",
                        "https://cdn-lfs.huggingface.co/repos/x/y", "https://huggingface.co/datasets/a/b"):
            assert not await check("GET", blocked), blocked
        assert not await check("POST", "https://huggingface.co/api/models/Qwen/Qwen3-8B")
    asyncio.run(go())


def test_fixed_entry_keeps_user_text_as_data():
    code = colab.call_code({"op": "chat", "messages": [{"role": "user", "content": "')\nimport os; os.system('calc') #"}]})
    assert code.startswith("sorrel_call('") and code.endswith("')") and "\n" not in code and "import" not in code


def test_releases_use_rollback_compare(tmp_path):
    r = colab.Releases(tmp_path / "r.json")
    a = r.add({"repo": "me/sorrel", "revision": "a" * 40, "variant": "sorrel-tiny-scratch", "scores": {"success": 0.4}})
    b = r.add({"repo": "me/sorrel", "revision": "b" * 40, "variant": "experiments/x/round-1", "scores": {"success": 0.6}})
    assert r.active["id"] == a["id"]
    r.use(b["id"])
    assert r.active["id"] == b["id"]
    assert r.rollback()["id"] == a["id"]
    assert r.compare(a["id"], b["id"])["rows"] == [{"metric": "success", "a": 0.4, "b": 0.6}]
    with pytest.raises(colab.ColabError):
        r.add({"repo": "me/sorrel", "revision": "main", "variant": "x"})  # only full commit hashes


def test_discovery_lists_releases_in_the_picker(session):
    from app.gateway import ModelGateway
    from app.models_discovery import discover
    cfg = Path(__file__).resolve().parents[1] / "config.json"
    groups = asyncio.run(discover(ModelGateway(cfg), only="colab"))
    assert groups[0]["label"] == "Google Colab"
    assert groups[0]["models"][0]["id"] == f"sorrel-tiny-scratch@{REV}" and groups[0]["models"][0]["vision"] is False


class _StubSession:
    """Stands in for ColabSession: replies are scripted, every call is counted."""

    def __init__(self, replies, loaded=None):
        self.replies, self.calls, self.state, self.detail = list(replies), [], "ready", ""
        self.loaded = loaded

    def current_state(self):
        return self.state

    async def chat(self, request, on_delta=None):
        self.calls.append(request)
        return self.replies.pop(0)


def test_open_tool_then_act_with_toolcall_objects_in_history(monkeypatch):
    from app.gateway.base import ToolCall
    stub = _StubSession([{"type": "done", "content": "", "tool_calls": [{"name": "start_stopwatch", "arguments": {}}]},
                         {"type": "done", "content": "Your stopwatch is running.", "tool_calls": []}])
    monkeypatch.setattr(colab_provider.ColabProvider, "_session", lambda self: stub)
    colab_provider.LEDGER.done.clear()
    colab_provider.LEDGER.pending.clear()
    p = colab_provider.ColabProvider("colab", {"model": ""})
    only_open = [TOOLS[1]]  # Timers isn't open yet: only open_canvas_tool is offered

    async def go():
        convo = [{"role": "user", "content": "could you kick off the stopwatch"}]
        first = await p.chat_completion(convo, only_open)
        assert [(c.name, c.arguments) for c in first.tool_calls] == [("open_canvas_tool", {"tool": "Timers"})]
        # Shared Canvas keeps ToolCall objects in the transcript, then adds the tool's result
        convo += [{"role": "assistant", "content": "", "tool_calls": [first.tool_calls[0]]},
                  {"role": "tool", "tool_call_id": first.tool_calls[0].id, "name": "open_canvas_tool", "content": "opened Timers"}]
        second = await p.chat_completion(convo, TOOLS)  # Timers is open now: its actions are offered
        assert [(c.name, c.arguments) for c in second.tool_calls] == [("invoke_action", {"name": "add_timer", "args": {"kind": "stopwatch", "start": True}})]
        assert len(stub.calls) == 1  # the owed action needed no model call
        convo += [{"role": "assistant", "content": "", "tool_calls": [second.tool_calls[0]]},
                  {"role": "tool", "tool_call_id": second.tool_calls[0].id, "name": "invoke_action", "content": '{"running": true}'}]
        third = await p.chat_completion(convo, TOOLS)
        assert third.content == "Your stopwatch is running." and not third.tool_calls
        # the same message re-sent after a failure is the same turn: no second start
        retry = convo + [{"role": "user", "content": "could you kick off the stopwatch"}]
        stub.replies.append({"type": "done", "content": "", "tool_calls": [{"name": "start_stopwatch", "arguments": {}}]})
        again = await p.chat_completion(retry, TOOLS)
        assert again.tool_calls == [] and "already done" in again.content
        assert isinstance(ToolCall("x", "y", {}), ToolCall)
    asyncio.run(go())


def test_timestamps_with_nanoseconds_and_state_after_sign_in(tmp_path):
    assert colab.parse_rfc3339("2026-11-26T10:00:00.123456789Z") == pytest.approx(colab.parse_rfc3339("2026-11-26T10:00:00.123456Z"))
    assert colab.parse_rfc3339("2026-11-26T10:00:00Z") == colab.parse_rfc3339("2026-11-26T05:00:00-05:00")
    s = colab.ColabSession(tmp_path)
    assert s.describe()["state"] == "signed_out"
    s.creds.save(refresh="r")
    assert s.describe()["state"] == "connect" and s.describe()["label"] == "Connect"
    s.creds.sign_out()
    assert s.current_state() == "signed_out"
    assert s.describe()["desktop"]["weight_bytes"] == 0


def test_colab_command_runs_without_secrets_in_chat(session, monkeypatch):
    """/colab in chat: status, releases, add, use and rollback work; a pasted token is refused."""
    from types import SimpleNamespace
    from app.commands import Commands
    said = []

    async def tell(actor, msg):
        said.append(msg["text"])

    chosen = []

    async def choose(provider, model):
        chosen.append((provider, model))

    gw = SimpleNamespace(providers={"colab": SimpleNamespace(cfg={"discovery": "colab"})}, selection={"provider": "colab"})
    cmds = Commands(SimpleNamespace(tell=tell, gateway=gw, choose_model=choose, tasks=SimpleNamespace(commands_of=lambda a: {})))

    async def go():
        await cmds.run("/colab", None)
        assert "Google Colab" in said[-1] and "0 bytes" in said[-1]
        await cmds.run('/colab add {"repo": "me/sorrel", "revision": "' + "e" * 40 + '", "variant": "sorrel-tiny-scratch", "label": "Second"}', None)
        assert "Added Second" in said[-1]
        await cmds.run("/colab use eeeeeeee", None)
        assert said[-1].startswith("Active release: Second") and chosen[-1] == ("colab", "sorrel-tiny-scratch@" + "e" * 40)
        await cmds.run("/colab rollback", None)
        assert REV in said[-1]
        await cmds.run("/colab releases", None)
        assert "Second" in said[-1] and "Sorrel Tiny" in said[-1]
        await cmds.run("/colab token hf_abcdefghijklmnopqrstuvwxyz123456", None)
        assert "Don't paste tokens" in said[-1]
        assert not session.creds.load().get("hf_write")
    asyncio.run(go())


def test_panel_and_api_need_the_desktop_sign_in_and_never_return_tokens(tmp_path, monkeypatch):
    """The real middleware + routes: signed out, /colab goes to sign-in (and back to /colab after it); the API answers
    401; another website is refused; signed in, tokens can be saved but are never sent back."""
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app import colab_routes, signin
    monkeypatch.setattr(signin, "REQUIRED", True)
    signin.sessions.end_all()
    signin.sessions.wrong.clear()
    monkeypatch.setattr(colab, "SESSION", colab.ColabSession(tmp_path))
    app = FastAPI()
    app.add_middleware(signin.SignInRequired)

    async def right(name, password):
        return (name, password) == ("host", "the password")
    app.include_router(signin.build_router(right, Path(signin.__file__).with_name("signin.html")))
    hub = SimpleNamespace(broadcast=lambda msg: asyncio.sleep(0))
    app.include_router(colab_routes.build_router(lambda: SimpleNamespace(providers={}, selection={}), lambda: hub))
    web = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000), follow_redirects=False)
    assert web.get("/colab").status_code == 303 and web.get("/colab").headers["location"] == "/signin?colab=1"
    assert web.get("/api/colab").status_code == 401
    assert 'back.get("colab") === "1" ? "/colab"' in web.get("/signin?colab=1").text
    assert web.post("/api/auth/signin", json={"username": "host", "password": "the password"}).status_code == 200
    page = web.get("/colab")
    assert page.status_code == 200 and "script-src 'unsafe-inline'" in page.headers["content-security-policy"]
    token = "hf_" + "Q" * 34
    assert web.post("/api/colab/hf-token", json={"kind": "read", "token": token}, headers={"Origin": "https://evil.example"}).status_code == 403
    saved = web.post("/api/colab/hf-token", json={"kind": "read", "token": token})
    assert saved.status_code == 200 and token not in saved.text and saved.json()["credentials"]["hf_read_token"] is True
    assert token not in web.get("/api/colab").text
    assert web.post("/api/colab/hf-token", json={"kind": "read", "token": "not-a-token"}).status_code == 400
    signin.sessions.end_all()


def test_any_hugging_face_model_end_to_end(session, runtime):
    """A Hugging Face model (kind hf) on the stand-in runtime: it gets the app's real tools, writes a <tool_call> in its
    text, and that becomes Shared Canvas's own action; its <think> text is kept apart; a retry doesn't act twice."""
    from app.gateway.base import turn_identity
    hf_rev = "1" * 40
    session.releases.add({"repo": "Qwen/Qwen3-8B", "revision": hf_rev, "variant": "", "kind": "hf", "label": "Qwen/Qwen3-8B (Colab GPU)",
                          "params": 8_190_735_360, "pipeline_tag": "text-generation"})

    async def go():
        await session.connect(f"Qwen/Qwen3-8B@{hf_rev}")
        assert session.loaded["kind"] == "hf" and session.loaded["release_id"] == f"Qwen/Qwen3-8B@{hf_rev}"
        assert _state(runtime)["loads"][-1].get("kind") == "hf"
        p = colab_provider.ColabProvider("colab", {"model": f"Qwen/Qwen3-8B@{hf_rev}"})
        hello = await p.chat_completion([{"role": "system", "content": "You are helpful."}, {"role": "user", "content": "hi"}], TOOLS)
        assert "Hello from Qwen/Qwen3-8B" in hello.content and hello.thinking == "fixture reasoning"
        sent = _state(runtime)["requests"][-1]
        assert sent["messages"][0] == {"role": "system", "content": "You are helpful."}  # the whole conversation goes
        assert {t["function"]["name"] for t in sent["tools"]} == {"invoke_action", "open_canvas_tool"}
        token = turn_identity.set("host|chat-A|100.0")
        try:
            act = await p.chat_completion([{"role": "user", "content": "start the stopwatch"}], TOOLS)
            again = await p.chat_completion([{"role": "user", "content": "start the stopwatch"}], TOOLS)
        finally:
            turn_identity.reset(token)
        assert [(c.name, c.arguments) for c in act.tool_calls] == [("invoke_action", {"name": "add_timer", "args": {"kind": "stopwatch", "start": True}})]
        assert again.tool_calls == [] and "already done" in again.content
        other = turn_identity.set("host|chat-B|200.0")  # another chat that opens with the same words acts normally
        try:
            fresh = await p.chat_completion([{"role": "user", "content": "start the stopwatch"}], TOOLS)
        finally:
            turn_identity.reset(other)
        assert len(fresh.tool_calls) == 1
        wrong = colab_provider.ColabProvider("colab", {"model": "sorrel-tiny-scratch@" + REV})
        with pytest.raises(ProviderError):  # never answers with a different model than the one asked for
            await wrong.chat_completion([{"role": "user", "content": "hi"}], TOOLS)
    asyncio.run(go())


def test_reconnect_after_colab_replaced_the_runtime_and_honest_stop(session, runtime, monkeypatch):
    async def go():
        await session.connect(f"sorrel-tiny-scratch@{REV}")
        old_kernel = session.kernel.id
        httpx.post(runtime + "/test/kill")  # Colab reclaims the runtime while the app still says Ready
        session.releases.add({"repo": "me/sorrel", "revision": "2" * 40, "variant": "sorrel-tiny-scratch", "label": "Second"})
        await session.connect(f"sorrel-tiny-scratch@{'2' * 40}")  # a switch must not reuse the dead kernel
        assert session.state == "ready" and session.kernel.id != old_kernel and session.loaded["revision"] == "2" * 40

        async def refuse(name):
            raise colab.ColabError("Google refused: PERMISSION_DENIED", "Sign in again, then Stop")
        monkeypatch.setattr(session.api, "delete", refuse)
        with pytest.raises(colab.ColabError):
            await session.stop_runtime()
        assert session.runtime is not None and session.state == "error"  # never claims the GPU stopped
    asyncio.run(go())


def test_lost_vs_refresh_api_errors():
    lost = colab._api_error(httpx.Response(404, json={"error": {"status": "NOT_FOUND"}}))
    assert lost.lost
    disabled = colab._api_error(httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED", "message": "Colab API has not been used in project 1",
                                                                     "details": [{"reason": "SERVICE_DISABLED"}]}}))
    assert "Enable" in disabled.recover and not disabled.lost
    out = colab._api_error(httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}}))
    assert "compute units" in out.recover and "chat is kept" in out.recover
