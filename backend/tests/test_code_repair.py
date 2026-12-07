"""An actual Code workflow repair keeps the rest of the user's source."""
import asyncio
import json
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.agent import Agent
from app.code_workflow import CodeDraftStream, apply_repair, syntax_symbol_hints
from app.gateway.base import Completion, ProviderError, ReplyStream, ToolCall, reply_stream, stream_text
from app.gateway.context_usage import begin_context, finish_context
from app.gateway.openai_compat import OpenAICompatProvider
from app.state import Workspace
from app.tasks import Tasks


BROKEN = """<!doctype html>
<title>Counter</title>
<h1>Keep this heading</h1>
<p id="count">0</p>
<script>
  const count = document.getElementById("count");
  updateCount(count);
  console.log("Keep this log");
</script>"""
FIXED = BROKEN.replace("updateCount(count);", 'count.textContent = "1";')


def test_failed_new_build_repairs_only_the_bad_statement():
    ws = Workspace()
    ws.load_tool({"id": "sample-code"})
    ws.adopt({}, {"code": "", "language": "html"})
    agent = Agent.__new__(Agent)
    agent.profile = {}
    agent._turn_context = ContextVar("code_repair_test", default=None)
    agent._thinking_note = lambda _: ""
    agent._set_status = agent._telemetry = agent._note_thinking = agent._broadcast_chat = AsyncMock()
    agent.code_draft = AsyncMock()
    agent.hub = AsyncMock()
    replies = iter([
        Completion(content=BROKEN),
        Completion(content=json.dumps({"changes": [{"find": "updateCount(count);", "replace": 'count.textContent = "1";'}]})),
    ])

    async def model(_tier, messages, tools):
        context = await begin_context(messages, tools, "QA Code model", 16384, False)
        await finish_context(context, 128, 30)
        return next(replies)

    agent._model = model
    agent._canvas_action = AsyncMock(side_effect=[
        {"ok": False, "result": {"errors": [{"line": 7, "message": "updateCount is not defined"}]}},
        {"ok": True, "result": {"ran": True}},
        {"ok": True, "result": {"message": "Found body"}},
    ])
    history = []
    turn = {"canvas_target": {"id": "sample-code"}}
    stream = ReplyStream(AsyncMock())
    stream.on_context = AsyncMock()

    async def run():
        token = reply_stream.set(stream)
        try:
            return await agent._maybe_write_code("Make a counter app in Code.", history, turn, ws, None)
        finally:
            reply_stream.reset(token)

    assert asyncio.run(run())
    assert ws.state["code"] == FIXED
    assert [call.args[0] for call in agent._canvas_action.await_args_list] == ["run_code", "run_code", "test_preview"]
    assert stream.on_context.await_count == 4
    assert stream.on_context.await_args.args[0]["input"] == 128


@pytest.mark.parametrize("find", [BROKEN, "a nonexistent statement", "<"])
def test_whole_file_and_ambiguous_repairs_are_rejected(find):
    with pytest.raises(ValueError, match="existing code was kept"):
        apply_repair(BROKEN, json.dumps({"changes": [{"find": find, "replace": "replacement"}]}))


def test_interrupted_code_preserves_the_streamed_source():
    workspace = Workspace()
    workspace.load_tool({"id": "sample-code"})
    workspace.adopt({}, {"code": FIXED, "language": "html"})
    agent = Agent.__new__(Agent)
    agent._turn_context = ContextVar("interrupted_code_test", default=None)
    agent._thinking_note = lambda _: ""
    agent.code_draft = agent._set_status = agent._telemetry = AsyncMock()
    agent.hub = AsyncMock()
    partial = "<!doctype html>\n<html><body>\n<h1>New calculator</h1>\n"

    async def interrupted(*_):
        await stream_text("\x60\x60\x60html\n" + partial)
        raise ProviderError("local: ")

    agent._model = interrupted
    result = asyncio.run(agent._write_code(workspace, {"task": "Make a calculator app", "language": "html"}, None))
    assert result["draft_saved"]
    assert "interrupted" in result["error"].lower()
    assert workspace.state["code"] == FIXED
    assert workspace.state["code_draft"]["source"].startswith(partial)


def test_local_code_continues_a_truncated_draft_and_runs_the_combined_source():
    workspace = Workspace()
    workspace.load_tool({"id": "sample-code"})
    workspace.adopt({}, {"code": FIXED, "language": "html"})
    agent = Agent.__new__(Agent)
    agent.gateway = SimpleNamespace(selection={"kind": "model", "provider": "local"})
    agent._turn_context = ContextVar("continued_code_test", default=None)
    agent._thinking_note = lambda _: ""
    agent._set_status = agent._telemetry = agent._note_thinking = AsyncMock()
    agent.code_draft = AsyncMock()
    agent.hub = AsyncMock()
    agent._canvas_action = AsyncMock(return_value={"ok": True, "result": {"message": "Preview passed"}})
    prefix = "<!doctype html>\n<html><body>\n<h1>New calculator</h1>\n"
    calls = []

    async def model(tier, messages, tools):
        assert workspace.state["code"] == FIXED
        calls.append(messages)
        if len(calls) == 1:
            return Completion(content="\x60\x60\x60html\n" + prefix + "<but", provider="local", finish_reason="length")
        assert reply_stream.get().assistant_prefix == prefix + "<but"
        return Completion(content="ton>Add</button>\n</body></html>", provider="local", finish_reason="stop")

    agent._model = model
    result = asyncio.run(agent._write_code(workspace, {"task": "Make a calculator app", "language": "html"}, None))
    assert result["ok"] and result["saved"] and len(calls) == 2
    assert workspace.state["code"] == prefix + "<button>Add</button>\n</body></html>"
    assert "code_draft" not in workspace.state
    assert [call.args[0] for call in agent._canvas_action.await_args_list] == ["run_code", "test_preview"]
    assert any(call.args[1]["phase"] == "resuming" for call in agent.code_draft.await_args_list)


def test_local_code_stream_retains_output_when_the_server_closes_without_a_finish():
    provider = OpenAICompatProvider("local", {"base_url": "http://127.0.0.1:1/v1", "model": "test"})
    provider.can_stop_thinking = True
    provider.thinking_mode = "high"
    partial = "<!doctype html>\n<button"
    tail = ' id="add"'

    def server(request):
        payload = json.loads(request.content)
        assert payload["messages"][-1] == {"role": "assistant", "content": partial}
        assert payload["chat_template_kwargs"]["enable_thinking"] is False
        return httpx.Response(200, content="data: " + json.dumps({"choices": [{"delta": {"content": tail}}]}) + "\n\n")

    provider._client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(server))
    draft = CodeDraftStream(AsyncMock(), limit=200, assistant_prefix=partial)

    async def check():
        marker = reply_stream.set(draft)
        try:
            with pytest.raises(ProviderError, match="before it signaled completion"):
                await provider.chat_completion([{"role": "user", "content": "Make a calculator"}])
        finally:
            reply_stream.reset(marker)

    asyncio.run(check())
    assert draft.partial() == tail


def test_plan_verification_requires_a_relevant_run_or_inspection(tmp_path):
    agent = Agent.__new__(Agent)
    agent.tasks = Tasks(tmp_path / "tasks.json")
    turn = {"chat_id": "qa", "plan_active": True}
    agent._turn_context = ContextVar("plan_verify_test", default=turn)
    agent._actor_context = ContextVar("plan_actor_test", default=None)
    agent._tell_plan = AsyncMock()
    plan = agent.tasks.start_plan(None, "qa", "Fix the counter", [
        "Reproduce the error by running Code", "Run Code again and verify the preview works",
    ], approved=True)
    turn["plan_id"] = plan["id"]
    run = ToolCall("1", "invoke_action", {"name": "run_code"})
    failure = {"ok": False, "result": {"errors": [{"line": 7}]}}

    async def check():
        assert not (await agent._plan_steps({"done": [1]}))["ok"]
        agent._note_plan_check(turn, run, failure)
        assert (await agent._plan_steps({"done": [1]}))["ok"]  # the failure was reproduced
        agent._note_plan_check(turn, run, failure)
        assert not (await agent._plan_steps({"done": [2]}))["ok"]  # the same failure is not a successful retest
        agent._note_plan_check(turn, run, {"ok": True, "result": {"errors": []}})
        assert (await agent._plan_steps({"done": [2]}))["ok"]
        assert plan["status"] == "done"

    asyncio.run(check())


def test_syntax_symbol_hints_duplicate_undefined_and_braces():
    src = """<!doctype html><html><body><script>
const player = { hp: 100 };
const enemy = { hp: 50 };
const player = { hp: 80 };
function attack() {
  return playr.hp - 10;
</script></body></html>"""
    errors = [
        {"line": 4, "message": "Identifier 'player' has already been declared"},
        {"line": 6, "message": "ReferenceError: playr is not defined"},
        {"line": 7, "message": "SyntaxError: Unexpected end of input"},
    ]
    hints = syntax_symbol_hints(src, errors)
    joined = "\n".join(hints)
    assert "line(s) 2, 4" in joined
    assert "closest declared symbol(s): player" in joined
    assert "missing 1 closing '}'" in joined
