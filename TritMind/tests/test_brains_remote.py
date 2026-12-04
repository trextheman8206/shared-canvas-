"""OpenAI-compatible brain against a fake local server; Claude brain with a fake SDK client."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tritmind.brains import BrainError, Message, ToolCall, ToolSpec
from tritmind.brains.anthropic_api import FALLBACK_BETA, ClaudeBrain
from tritmind.brains.openai_compat import OpenAICompatBrain

TOOLS = [ToolSpec("calculator", "Do math.", {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]})]
PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


# --------------------------------------------------------------------------- fake OpenAI-style server
class FakeServer:
    def __init__(self, handler):
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                status, payload, sse = handler(body)
                if sse:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for event in payload:
                        self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")
                    return
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def close(self):
        self.httpd.shutdown()


def answer(content="", tool_calls=None, reasoning=None, finish="stop"):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    if reasoning:
        msg["reasoning_content"] = reasoning
    return {"choices": [{"message": msg, "finish_reason": finish}], "usage": {"prompt_tokens": 5, "completion_tokens": 3}}


def test_openai_native_tool_calls_images_and_reasoning():
    server = FakeServer(lambda body: (200, answer("", [{"id": "t1", "type": "function", "function": {"name": "calculator", "arguments": '{"expression": "2+2"}'}}], reasoning="thinking..."), False))
    try:
        brain = OpenAICompatBrain(base_url=server.url, model="m")
        reply = brain.chat([Message.system("sys"), Message.user("hi", images=[PNG])], tools=TOOLS, thinking=True)
        assert reply.tool_calls[0].name == "calculator" and reply.tool_calls[0].arguments == {"expression": "2+2"} and reply.tool_calls[0].id == "t1"
        assert reply.thinking == "thinking..." and reply.stop_reason == "tool_use"
        sent = server.requests[0]
        assert sent["tools"][0]["function"]["name"] == "calculator" and sent["chat_template_kwargs"]["enable_thinking"] is True
        assert sent["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/")
        # replaying the tool exchange uses OpenAI's shapes
        follow = [Message.user("hi"), reply.to_message(), Message.tool("4", tool_call_id="t1", name="calculator")]
        brain.chat(follow, tools=TOOLS)
        msgs = server.requests[1]["messages"]
        assert json.loads(msgs[1]["tool_calls"][0]["function"]["arguments"]) == {"expression": "2+2"}
        assert msgs[2] == {"role": "tool", "tool_call_id": "t1", "content": "4"}
    finally:
        server.close()


def test_openai_falls_back_to_text_protocol():
    def handler(body):
        if "tools" in body:
            return 400, {"error": {"message": "this model does not support tools"}}, False
        return 200, answer('<think>ok</think>Sure.\n<tool_call>\n{"name": "calculator", "arguments": {"expression": "1+1"}}\n</tool_call>'), False

    server = FakeServer(handler)
    try:
        brain = OpenAICompatBrain(base_url=server.url, model="m")
        reply = brain.chat([Message.user("add")], tools=TOOLS)
        assert reply.tool_calls[0].arguments == {"expression": "1+1"} and reply.text == "Sure." and reply.thinking == "ok"
        assert brain.native_tools is False and "<tools>" in server.requests[-1]["messages"][0]["content"]
    finally:
        server.close()


def test_openai_streaming_and_errors():
    events = [
        {"choices": [{"delta": {"content": "Hel"}}]},
        {"choices": [{"delta": {"content": "lo"}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "s1", "function": {"name": "calcu", "arguments": '{"expr'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "lator", "arguments": 'ession": "3"}'}}]}, "finish_reason": "tool_calls"}]},
    ]
    server = FakeServer(lambda body: (200, events, True))
    try:
        tokens = []
        reply = OpenAICompatBrain(base_url=server.url, model="m").chat([Message.user("x")], tools=TOOLS, on_token=tokens.append)
        assert "".join(tokens) == "Hello" and reply.text == "Hello" and reply.tool_calls[0].name == "calculator"
        assert reply.tool_calls[0].arguments == {"expression": "3"}
    finally:
        server.close()
    with pytest.raises(BrainError, match="Is it running"):
        OpenAICompatBrain(base_url="http://127.0.0.1:9/v1", model="m", timeout=3).chat([Message.user("x")])


# --------------------------------------------------------------------------- fake Anthropic client
class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeStream:
    def __init__(self, message, events):
        self.message, self.events = message, events

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self.events)

    def get_final_message(self):
        return self.message


class FakeMessages:
    def __init__(self, owner, beta):
        self.owner, self.beta = owner, beta

    def stream(self, **params):
        self.owner.calls.append({"beta": self.beta, **params})
        if self.beta and self.owner.reject_beta:
            raise TypeError("stream() got an unexpected keyword argument 'fallbacks'")
        return FakeStream(self.owner.message, self.owner.events)


class FakeClient:
    def __init__(self, message, events=(), reject_beta=False):
        self.message, self.events, self.reject_beta, self.calls = message, list(events), reject_beta, []
        self.messages = FakeMessages(self, False)
        self.beta = Obj(messages=FakeMessages(self, True))


def claude_message(blocks, stop="end_turn", **extra):
    return Obj(content=blocks, stop_reason=stop, usage=Obj(input_tokens=10, output_tokens=5), **extra)


def test_claude_request_shape_and_parsing():
    blocks = [Obj(type="thinking", thinking="Let me see.", signature="sig"), Obj(type="text", text="Calling."),
              Obj(type="tool_use", id="tu1", name="calculator", input={"expression": "2+2"})]
    events = [Obj(type="content_block_delta", delta=Obj(type="text_delta", text="Calling."))]
    client = FakeClient(claude_message(blocks, "tool_use"), events)
    brain = ClaudeBrain(client=client, effort="high")
    tokens = []
    reply = brain.chat([Message.system("sys"), Message.user("hi", images=[PNG])], tools=TOOLS, temperature=0.9, on_token=tokens.append)
    call = client.calls[0]
    assert call["beta"] and call["betas"] == [FALLBACK_BETA] and call["fallbacks"] == "default"
    assert call["model"] == "claude-opus-5-5" and call["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert call["output_config"] == {"effort": "high"} and call["system"] == "sys"
    assert "temperature" not in call and "top_p" not in call and "tool_choice" not in call
    assert call["tools"][0]["eager_input_streaming"] is True and call["tools"][0]["input_schema"]["required"] == ["expression"]
    assert call["messages"][0]["content"][0]["type"] == "image"
    assert tokens == ["Calling."] and reply.thinking == "Let me see." and reply.stop_reason == "tool_use"
    assert reply.tool_calls[0].id == "tu1" and reply.tool_calls[0].arguments == {"expression": "2+2"}
    assert reply.provider_data["anthropic_content"][0]["signature"] == "sig"


def test_claude_conversion_replays_blocks_and_merges_tool_results():
    brain = ClaudeBrain(client=FakeClient(claude_message([])))
    raw = [{"type": "thinking", "thinking": "x", "signature": "s"}, {"type": "tool_use", "id": "a", "name": "calculator", "input": {}}]
    assistant = Message.assistant("", tool_calls=[ToolCall("calculator", {}, id="a"), ToolCall("calculator", {}, id="b")])
    assistant.provider_data = {"anthropic_content": raw}
    system, msgs = brain.convert([Message.system("s"), Message.user("q"), assistant, Message.tool("1", "a"), Message.tool("Error: boom", "b"), Message.user("next")])
    assert system == "s" and msgs[1]["content"] is raw
    results = msgs[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["a", "b"] and results[1]["is_error"] is True
    assert msgs[3]["role"] == "user"
    _, msgs = brain.convert([Message.assistant("hello")])
    assert msgs[0]["role"] == "user"  # must start with a user turn


def test_claude_fallback_retry_refusal_and_truncated_tools():
    client = FakeClient(claude_message([Obj(type="text", text="ok")]), reject_beta=True)
    brain = ClaudeBrain(client=client)
    assert brain.chat([Message.user("hi")], thinking=True).text == "ok"
    assert brain.use_fallbacks is False and client.calls[-1]["beta"] is False and client.calls[-1]["output_config"] == {"effort": "xhigh"}
    refusal = ClaudeBrain(client=FakeClient(claude_message([], "refusal", stop_details=Obj(category="cyber")))).chat([Message.user("x")])
    assert refusal.stop_reason == "refusal" and "cyber" in refusal.text
    cut = ClaudeBrain(client=FakeClient(claude_message([Obj(type="tool_use", id="t", name="calculator", input={"expr": "1"})], "max_tokens"))).chat([Message.user("x")], tools=TOOLS)
    assert cut.stop_reason == "max_tokens" and cut.tool_calls == []
