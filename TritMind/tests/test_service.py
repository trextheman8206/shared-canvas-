"""The TritMind service: TritMind as a model (OpenAI-compatible) for Shared Canvas's model picker."""
import json
import os
import subprocess
import textwrap
import time
import urllib.error
import urllib.request

import pytest

from tritmind import Config
from tritmind.agent import TritMind
from tritmind.brains import ScriptedBrain
from tritmind.mcp_server import NO_BRAIN, NoBrain, TritMindMCP, load_settings
from tritmind.service import (SKILLS, ModelTurns, TritMindService, from_openai, install_model_provider, model_provider_entry,
                              providers_with_tritmind, service_info, tools_from_openai)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SC_BACKEND = os.path.join(os.path.dirname(ROOT), "backend")
SC_PYTHON = os.path.join(SC_BACKEND, ".venv", "Scripts", "python.exe")
NOTE_TOOL = {"type": "function", "function": {"name": "canvas_add_note", "description": "Add a sticky note to the canvas.",
                                              "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}}


def brain_for_model_mode():
    def reply(messages, tools):
        last = messages[-1]
        if last.role == "tool" and last.name == "tritmind_recall":
            return f"From my memory: {last.content[:300]}"
        text = last.content.lower()
        if "remember" in text and "lists" in text:
            return '<tool_call>\n{"name": "tritmind_recall", "arguments": {"query": "lists"}}\n</tool_call>'
        if "note" in text:
            return 'Sure!\n<tool_call>\n{"name": "canvas_add_note", "arguments": {"text": "hi"}}\n</tool_call>'
        return "Hi! I'm TritMind."

    return ScriptedBrain(default=reply)


def make_logic(tmp_path, brain=None):
    settings = load_settings({"TRITMIND_DATA": str(tmp_path / "data")})
    agent = TritMind(Config(name="Trit", brain="mock", data_dir=settings["data_dir"], verbose=False, use_council=False),
                     brain=brain or brain_for_model_mode(), confirm=lambda q: False)
    agent.memory.add("knowledge", "Python lists keep insertion order and can hold mixed types.")
    return TritMindMCP(settings, agent=agent)


def test_conversions():
    msgs = from_openai([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}]},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "canvas_add_note", "arguments": "{\"text\": \"x\"}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ])
    assert [m.role for m in msgs] == ["system", "user", "assistant", "tool"]
    assert msgs[1].images == ["data:image/png;base64,AAA"] and msgs[2].tool_calls[0].arguments == {"text": "x"} and msgs[3].tool_call_id == "c1"
    specs = tools_from_openai([NOTE_TOOL, {"type": "function", "function": {"name": "mcp__TritMind__code", "parameters": {}}}])
    assert [s.name for s in specs] == ["canvas_add_note"]  # TritMind's own connector tools are not passed back to itself


def test_model_turns(tmp_path):
    turns = ModelTurns(make_logic(tmp_path))
    plain = turns.answer([{"role": "system", "content": "You are in Shared Canvas."}, {"role": "user", "content": "thank you, hello!"}], [NOTE_TOOL], lambda t: None)
    assert plain["content"] == "Hi! I'm TritMind." and not plain["tool_calls"]
    assert turns.logic.agent.emotions.is_feeling("grateful")
    seen = []
    skill = turns.answer([{"role": "user", "content": "do you remember anything about lists?"}], [NOTE_TOOL], seen.append)
    assert skill["content"].startswith("From my memory:") and "insertion order" in skill["content"]
    assert any("recall" in s for s in seen)
    handed_back = turns.answer([{"role": "user", "content": "please add a note saying hi"}], [NOTE_TOOL], lambda t: None)
    assert [c.name for c in handed_back["tool_calls"]] == ["canvas_add_note"] and handed_back["content"] == "Sure!"
    # the prompt TritMind's brain saw: Shared Canvas's system prompt + TritMind's identity and feelings, and both kinds of tools
    call = turns.logic.agent.brain.calls[0]
    assert call["messages"][0].content.startswith("You are in Shared Canvas.") and "TritMind" in call["messages"][0].content
    assert {t.name for t in call["tools"]} == {"canvas_add_note"} | {s.name for s in SKILLS}


def test_without_a_brain_the_model_explains(tmp_path):
    settings = load_settings({"TRITMIND_DATA": str(tmp_path / "data"), "TRITMIND_BRAIN": "openai"})  # App server, no key yet
    logic = TritMindMCP(settings)
    assert isinstance(logic.agent.brain, NoBrain)
    out = ModelTurns(logic).answer([{"role": "user", "content": "hi"}], [], lambda t: None)
    assert out["content"] == NO_BRAIN


def _post(url, body, token, stream=False):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=30)


def _sse(resp):
    content, reasoning, calls, finish, done = "", "", [], None, False
    for raw in resp:
        line = raw.decode().strip()
        if line == "data: [DONE]":
            done = True
            break
        if not line.startswith("data:"):
            continue
        choice = json.loads(line[5:])["choices"][0]
        delta = choice.get("delta") or {}
        content += delta.get("content") or ""
        reasoning += delta.get("reasoning_content") or ""
        calls += delta.get("tool_calls") or []
        finish = choice.get("finish_reason") or finish
    return content, reasoning, calls, finish, done


def test_http_service(tmp_path):
    service = TritMindService(make_logic(tmp_path), token="tok", port=0).start_background()
    try:
        assert json.loads(urllib.request.urlopen(service.url + "/health", timeout=10).read())["ok"]
        with pytest.raises(urllib.error.HTTPError) as no_key:
            urllib.request.urlopen(service.url + "/v1/models", timeout=10)
        assert no_key.value.code == 401
        req = urllib.request.Request(service.url + "/v1/models", headers={"Authorization": "Bearer tok"})
        assert json.loads(urllib.request.urlopen(req, timeout=10).read())["data"][0]["id"] == "TritMind"
        plain = json.loads(_post(service.url + "/v1/chat/completions", {"model": "TritMind", "messages": [{"role": "user", "content": "hello"}]}, "tok").read())
        assert plain["choices"][0]["message"]["content"] == "Hi! I'm TritMind." and plain["choices"][0]["finish_reason"] == "stop"
        content, reasoning, calls, finish, done = _sse(_post(service.url + "/v1/chat/completions",
                                                             {"model": "TritMind", "stream": True, "messages": [{"role": "user", "content": "add a note"}], "tools": [NOTE_TOOL]}, "tok"))
        assert done and finish == "tool_calls" and calls[0]["function"]["name"] == "canvas_add_note" and json.loads(calls[0]["function"]["arguments"]) == {"text": "hi"}
        assert "thinking" in reasoning and content == "Sure!"
        tool = json.loads(_post(service.url + "/api/tool", {"name": "feelings", "arguments": {}}, "tok").read())
        assert "trits:" in tool["text"] and tool["is_error"] is False
        bad = urllib.request.Request(service.url + "/v1/chat/completions", data=b"{}", method="POST",
                                     headers={"Authorization": "Bearer tok", "Content-Type": "text/plain"})
        with pytest.raises(urllib.error.HTTPError) as wrong_type:
            urllib.request.urlopen(bad, timeout=10)
        assert wrong_type.value.code == 415  # browsers can't sneak requests in as "simple" text posts
    finally:
        service.stop()


def test_installing_into_shared_canvas_config(tmp_path):
    sc = tmp_path / "Shared Canvas"
    (sc / "backend").mkdir(parents=True)
    original = {"active_profile": "auto", "providers": {"local": {"type": "local", "label": "Models"}}, "profiles": {"auto": {}}}
    (sc / "backend" / "config.json").write_text(json.dumps(original, indent=2))
    data = str(tmp_path / "data")
    ok, why = install_model_provider(data, shared_canvas=str(sc))
    cfg = json.loads((sc / "backend" / "config.json").read_text())
    # listed just above the local "Models" group, not at the bottom of the model list
    assert ok and why.startswith("Added") and list(cfg["providers"]) == ["tritmind", "local"]
    assert cfg["providers"]["tritmind"] == model_provider_entry(service_info(data))
    assert cfg["providers"]["tritmind"]["api_key"] == service_info(data)["token"]
    assert {k: v for k, v in cfg.items() if k != "providers"} == {k: v for k, v in original.items() if k != "providers"}
    backups = list(sc.glob("backup-before-tritmind-*/backend/config.json"))
    assert backups and json.loads(backups[0].read_text()) == original
    assert install_model_provider(data, shared_canvas=str(sc)) == (True, "TritMind is already in Shared Canvas's model list.")


def test_an_older_install_at_the_bottom_moves_up_and_keeps_the_original_backup(tmp_path):
    sc = tmp_path / "Shared Canvas"
    (sc / "backend").mkdir(parents=True)
    data = str(tmp_path / "data")
    entry = model_provider_entry(service_info(data))
    original = {"providers": {"local": {"type": "local"}}}
    backup = sc / f"backup-before-tritmind-{time.strftime('%Y-%m-%d')}" / "backend" / "config.json"
    backup.parent.mkdir(parents=True)
    backup.write_text(json.dumps(original))  # made when TritMind was first added
    older = {"active_profile": "auto", "providers": {"anthropic": {"type": "anthropic"}, "local": {"type": "local"},
                                                     "mock": {"type": "mock"}, "tritmind": entry}}
    (sc / "backend" / "config.json").write_text(json.dumps(older, indent=2))
    ok, why = install_model_provider(data, shared_canvas=str(sc))
    cfg = json.loads((sc / "backend" / "config.json").read_text())
    assert ok and why.startswith("Updated") and list(cfg["providers"]) == ["anthropic", "tritmind", "local", "mock"]
    assert cfg == older  # same settings, only the order changed
    assert json.loads(backup.read_text()) == original  # the first backup still holds the pre-TritMind settings
    no_local = providers_with_tritmind({"openai": {}, "tritmind": {"old": 1}}, entry)
    assert list(no_local) == ["tritmind", "openai"] and no_local["tritmind"] == entry


@pytest.mark.skipif(not os.path.exists(SC_PYTHON), reason="Shared Canvas isn't installed next to TritMind")
def test_shared_canvas_real_model_provider_talks_to_tritmind(tmp_path):
    """Shared Canvas's own OpenAI-compatible provider code (run with Shared Canvas's own Python) chats with TritMind."""
    service = TritMindService(make_logic(tmp_path), token="tok", port=0).start_background()
    script = textwrap.dedent(f"""
        import asyncio, json, sys
        sys.path.insert(0, {SC_BACKEND!r})
        from app.gateway.openai_compat import OpenAICompatProvider
        cfg = json.loads({json.dumps({**model_provider_entry({"url": service.url, "token": "tok"}), "timeout": 30, "max_time": 120})!r})
        p = OpenAICompatProvider("tritmind", cfg)
        tools = [json.loads({json.dumps(NOTE_TOOL["function"])!r})]
        async def go():
            out = {{}}
            for key, text in (("hello", "hello there"), ("note", "please add a note saying hi"), ("recall", "do you remember anything about lists?")):
                r = await p.chat_completion([{{"role": "system", "content": "You are in Shared Canvas."}}, {{"role": "user", "content": text}}], tools=tools)
                out[key] = {{"content": r.content, "thinking": r.thinking, "calls": [[c.name, c.arguments] for c in r.tool_calls], "finish": r.finish_reason}}
            print(json.dumps(out))
        asyncio.run(go())
    """)
    try:
        run = subprocess.run([SC_PYTHON, "-c", script], capture_output=True, text=True, timeout=180, cwd=SC_BACKEND)
    finally:
        service.stop()
    assert run.returncode == 0, run.stderr[-2000:]
    out = json.loads(run.stdout.strip().splitlines()[-1])
    assert out["hello"]["content"] == "Hi! I'm TritMind." and out["hello"]["finish"] == "stop"
    assert out["note"]["calls"] == [["canvas_add_note", {"text": "hi"}]] and out["note"]["finish"] == "tool_calls"
    assert "insertion order" in out["recall"]["content"] and "recall" in out["recall"]["thinking"]


def test_restarting_the_service_picks_up_a_new_app_server_key(tmp_path, monkeypatch):
    """A running service keeps the brain it started with; setup's restart makes it think with a newly saved key."""
    import socket

    from test_mcp_server import FakeAppServer
    from tritmind.service import call_service, ensure_running, restart_service

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    data = tmp_path / "data"
    for name in ("TRITMIND_BASE_URL", "TRITMIND_API_KEY", "TRITMIND_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRITMIND_BRAIN", "openai")  # the App server way (TritMind's own model is the default)
    monkeypatch.setenv("TRITMIND_DATA", str(data))  # the spawned service inherits these
    monkeypatch.setenv("TRITMIND_SERVICE_PORT", str(port))
    monkeypatch.setenv("TRITMIND_WAIT", "20")
    think = {"name": "think", "arguments": {"question": "What is 2+2?", "depth": 1}}
    app = FakeAppServer()
    info = None
    try:
        info = ensure_running(str(data), follow=False)
        assert info, "the service didn't start"
        assert call_service(info, "/api/tool", think) == {"text": NO_BRAIN, "is_error": True}
        (data / "shared_canvas.json").write_text(json.dumps({"base_url": app.url, "model": "shared-canvas", "api_key": "sc-test", "brain": "openai"}))
        assert call_service(info, "/api/tool", think)["text"] == NO_BRAIN  # the key alone doesn't reach a running service
        info = restart_service(str(data), follow=False)
        assert info, "the service didn't come back after the restart"
        after = call_service(info, "/api/tool", think)
        assert after["is_error"] is False and "The answer is 4." in after["text"]
        assert app.requests and all(r["model"] == "shared-canvas" for r in app.requests)
    finally:
        if info:
            try:
                call_service(info, "/api/shutdown", {}, timeout=10)
            except Exception:
                pass
        app.close()
