"""A long local-AI task must fit the model's memory instead of failing with exceed_context_size_error."""
import asyncio
import json

import httpx

from app.gateway import fit_context
from app.gateway.base import ToolCall
from app.gateway.openai_compat import OpenAICompatProvider

ERROR = ('{"error":{"code":400,"message":"request (16997 tokens) exceeds the available context size (16384 tokens), '
         'try increasing it","type":"exceed_context_size_error","n_prompt_tokens":16997,"n_ctx":16384}}')


def long_task(results: int = 12, size: int = 6000) -> list[dict]:
    msgs = [{"role": "system", "content": "You are a coding assistant."},
            {"role": "user", "content": "old question"}, {"role": "assistant", "content": "old answer"},
            {"role": "user", "content": "Build a 3D knight character asset"}]
    for i in range(results):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [ToolCall(id=f"c{i}", name="read_code_lines", arguments={"n": i})]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "name": "read_code_lines", "content": f"result {i} " + "x" * size})
    return msgs


def test_small_requests_are_untouched():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
    assert fit_context.fit(msgs, 1000) == (msgs, False)


def test_older_results_shrink_first_and_the_newest_stay_whole():
    msgs = long_task()
    out, trimmed = fit_context.fit(msgs, 9000)
    assert trimmed and fit_context.total(out) <= 9000
    tool = [m for m in out if m["role"] == "tool"]
    assert tool[-1]["content"] == msgs[-1]["content"] and tool[-2]["content"] == msgs[-3]["content"]
    assert fit_context.TRIMMED_RESULT in tool[0]["content"]
    assert out[-1] is not msgs[-1] and msgs[5]["content"].endswith("x")  # the chat itself is not changed


def test_old_turns_are_left_out_at_a_user_message_so_no_tool_result_is_orphaned():
    msgs = long_task(results=2, size=100)
    msgs[2]["content"] = "old answer " + "y" * 60000
    out, trimmed = fit_context.fit(msgs, 2000)
    assert trimmed and fit_context.total(out) <= 2000
    assert out[0]["role"] == "system" and fit_context.LEFT_OUT in out[0]["content"]
    assert out[1] == msgs[3]  # starts at the current request
    ids = {c.id for m in out for c in m.get("tool_calls") or []}
    assert all(m["tool_call_id"] in ids for m in out if m["role"] == "tool")


def test_one_huge_turn_is_cut_in_the_middle_keeping_both_ends():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "START " + "z" * 90000 + " END"}]
    out, trimmed = fit_context.fit(msgs, 5000)
    assert trimmed and fit_context.total(out) <= 5000
    assert out[1]["content"].startswith("START") and out[1]["content"].endswith("END")


def test_llama_cpp_overflow_numbers_are_read():
    assert fit_context.overflow_numbers("HTTP 400: " + ERROR) == (16997, 16384)
    assert fit_context.overflow_numbers("HTTP 500: something else") is None


def provider(window=16384):
    p = OpenAICompatProvider("local", {"base_url": "http://127.0.0.1:1/v1", "model": "test"})
    p.can_stop_thinking = True
    p.context_limit = window
    return p


def ok(text="done"):
    lines = [json.dumps({"choices": [{"delta": {"content": text}}]}),
             json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 1}})]
    return httpx.Response(200, content="".join(f"data: {l}\n\n" for l in lines) + "data: [DONE]\n\n")


def test_a_long_task_is_fitted_before_it_is_sent():
    sent = []

    def server(request):
        sent.append(json.loads(request.content))
        return ok()

    p = provider()
    p._client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(server))
    result = asyncio.run(p.chat_completion(long_task(results=12, size=6000)))  # ~25k tokens of results
    assert result.content == "done" and len(sent) == 1
    size = sum(len(json.dumps(m)) for m in sent[0]["messages"]) // 3
    assert size < 16384


def test_if_the_model_still_refuses_it_retries_smaller():
    sent = []

    def server(request):
        sent.append(json.loads(request.content))
        return httpx.Response(400, content=ERROR) if len(sent) == 1 else ok()

    p = provider()
    p._client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(server))
    result = asyncio.run(p.chat_completion(long_task(results=12, size=6000)))
    assert result.content == "done" and len(sent) == 2
    assert len(json.dumps(sent[1]["messages"])) < len(json.dumps(sent[0]["messages"]))


def test_other_errors_are_not_retried():
    sent = []

    def server(request):
        sent.append(1)
        return httpx.Response(500, content="boom")

    p = provider()
    p._client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(server))
    try:
        asyncio.run(p.chat_completion([{"role": "user", "content": "hi"}]))
    except Exception as error:
        assert "500" in str(error)
    assert len(sent) == 1
