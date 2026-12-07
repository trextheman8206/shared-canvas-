"""Model-facing history stays small, intact, and separate from saved chat."""
import asyncio

import httpx
import pytest

from app.agent import _prune_images
from app.gateway.base import ProviderError, ToolCall
from app.gateway.openai_compat import OpenAICompatProvider


def _history(result_count=12):
    transcript = [{"role": "user", "content": "Build an example."}]
    for i in range(result_count):
        call = ToolCall(id=f"call-{i}", name="read_file", arguments={"line": i})
        transcript.extend([
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call.id, "content": f"head-{i} " + "x" * 8500 + f" tail-{i}"},
        ])
    return transcript


def test_long_tool_loop_shrinks_old_outputs_without_losing_structure():
    msgs = _history()
    projected = _prune_images(msgs)
    assert projected[0] == msgs[0] and projected[-4:] == msgs[-4:]
    assert projected[1::2] == msgs[1::2]
    assert [m["tool_call_id"] for m in projected[2::2]] == [m["tool_call_id"] for m in msgs[2::2]]
    assert projected[2]["content"].startswith("head-0") and projected[2]["content"].endswith("tail-0")
    assert sum(len(x["content"]) for x in projected) < sum(len(x["content"]) for x in msgs) * 0.45
    assert "shortened" not in msgs[2]["content"]


def test_preference_disables_text_compression_immediately():
    msgs = _history(22)
    assert _prune_images(msgs, compress=False) == msgs
    assert _prune_images(msgs) != msgs
    assert _prune_images(msgs, compress=False) == msgs


def _provider(payload):
    provider = OpenAICompatProvider("api", {"base_url": "https://example.test/v1", "model": "test"})
    provider._client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=payload)))
    return provider


@pytest.mark.parametrize("ending", [b"data: [DONE]\n\n",
    b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'])
def test_openai_compatible_accepts_either_completion_marker(ending):
    chunk = b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
    result = asyncio.run(_provider(chunk + ending).chat_completion([{"role": "user", "content": "hi"}]))
    assert result.content == "hello"


def test_openai_compatible_rejects_early_eof_without_local_output_limit():
    chunk = b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
    with pytest.raises(ProviderError, match="before it signaled completion"):
        asyncio.run(_provider(chunk).chat_completion([{"role": "user", "content": "hi"}]))


def test_context_savings_are_estimated_for_one_request_only():
    from app.agent import _measured_history
    from app.gateway.base import ReplyStream, reply_stream
    from app.gateway.context_usage import begin_context, finish_context

    async def check():
        seen = []

        async def emit(snapshot):
            seen.append(snapshot)

        stream = ReplyStream(emit)
        stream.on_context = emit
        token = reply_stream.set(stream)
        try:
            with _measured_history(_history(), compress=True) as projected:
                snapshot = await begin_context(projected, None, "test", None, False)
                assert snapshot["tool_history_tokens_saved"] > 10_000
                assert snapshot["tool_history_outputs_shortened"] > 0
                await finish_context(snapshot, 8000, 23)
            assert seen[-1]["tool_history_tokens_saved"] == snapshot["tool_history_tokens_saved"]
            assert seen[-1]["input"] == 8000
            with _measured_history(_history(), compress=False) as projected:
                second = await begin_context(projected, None, "test", None, False)
                assert "tool_history_tokens_saved" not in second
            third = await begin_context(_history(), None, "test", None, False)
            assert "tool_history_tokens_saved" not in third
        finally:
            reply_stream.reset(token)

    asyncio.run(check())

