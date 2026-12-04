"""serve.py's path for any Hugging Face model, with stand-in tokenizer/model objects (no downloads, no weights).
Checks the message conversion (tool calls, results, pictures), trimming to the context, streaming, dedupe and the
16/8/4-bit choice."""
import base64
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sorrel import serve  # noqa: E402


class StandInTokenizer:
    def __init__(self):
        self.calls = []

    def apply_chat_template(self, msgs, tools=None, **options):
        self.calls.append({"msgs": msgs, "tools": tools, "options": options})
        n = sum(len(m["content"]) if isinstance(m["content"], str) else 5 for m in msgs)
        ids = torch.ones((1, max(1, n)), dtype=torch.long)
        return {"input_ids": ids, "attention_mask": ids}

    def encode(self, text, add_special_tokens=False):
        return text.split()


class StandInModel:
    device = "cpu"

    def __init__(self, pieces):
        self.pieces = pieces

    def generate(self, input_ids, attention_mask, max_new_tokens, streamer):
        for piece in self.pieces:
            streamer.on_finalized_text(piece)
        streamer.on_finalized_text("", stream_end=True)


def run(server, req):
    buf = io.StringIO()
    with redirect_stdout(buf):
        out = server.chat(req)
    records = [json.loads(line[len(serve.RECORD_MARK):]) for line in buf.getvalue().split("\n") if line.startswith(serve.RECORD_MARK)]
    return out, records


def hf_server(pieces, vision=False, ctx=400):
    pytest.importorskip("transformers")
    s = serve.Server()
    tok = StandInTokenizer()
    s.hf = {"model": StandInModel(pieces), "tok": tok, "proc": None, "vision": vision, "ctx": ctx}
    s.release = {"release_id": "Qwen/Qwen3-8B@" + "1" * 40, "revision": "1" * 40, "variant": "", "kind": "hf"}
    return s, tok


def test_any_model_gets_the_conversation_tools_and_streams():
    s, tok = hf_server(["<think>plan</think>", "Hello", " there"])
    tools = [{"type": "function", "function": {"name": "invoke_action", "parameters": {"type": "object"}}}]
    out, records = run(s, {"id": "r1", "generation": {"max_new_tokens": 100}, "tools": tools, "messages": [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "x" * 300},  # too long for the context: trimmed away
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function",
                                                               "function": {"name": "invoke_action", "arguments": "{\"name\": \"add_timer\"}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "invoke_action", "content": "ok"},
        {"role": "user", "content": "hi"}]})
    assert out["type"] == "done" and out["content"] == "<think>plan</think>Hello there"
    assert [r["text"] for r in records if r.get("type") == "delta"] == ["<think>plan</think>", "Hello", " there"]
    first = tok.calls[0]
    assert first["tools"] == tools and first["options"]["return_dict"] is True
    assert first["msgs"][2]["tool_calls"][0]["function"]["arguments"] == {"name": "add_timer"}  # JSON string -> dict
    assert first["msgs"][3] == {"role": "tool", "content": "ok", "tool_call_id": "c1", "name": "invoke_action"}
    final = tok.calls[-1]["msgs"]
    assert [m["role"] for m in final] == ["system", "user"] and final[1]["content"] == "hi"  # never an orphaned tool turn
    again, _ = run(s, {"id": "r1", "messages": [{"role": "user", "content": "hi"}]})
    assert again["duplicate"] and again["content"] == out["content"]  # a retry never generates twice


def test_pictures_reach_a_vision_model_as_images():
    pytest.importorskip("PIL")
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (255, 0, 0)).save(buf, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    msgs = serve.hf_messages([{"role": "user", "content": [{"type": "text", "text": "what color?"},
                                                          {"type": "image_url", "image_url": {"url": url}}]}], vision=True)
    parts = msgs[0]["content"]
    assert parts[0] == {"type": "text", "text": "what color?"} and parts[1]["type"] == "image"
    assert parts[1]["image"].getpixel((0, 0)) == (255, 0, 0)
    text_only = serve.hf_messages([{"role": "user", "content": [{"type": "text", "text": "hi"},
                                                               {"type": "image_url", "image_url": {"url": url}}]}], vision=False)
    assert text_only[0]["content"] == "hi"


@pytest.mark.parametrize("params,free,expected", [
    (1_500_000_000, 15.0, "16bit"),   # small: full 16-bit on a T4
    (8_190_735_360, 15.0, "8bit"),    # Qwen3-8B on a T4: 8-bit
    (14_000_000_000, 15.0, "4bit"),   # 14B on a T4: 4-bit
    (8_190_735_360, 40.0, "16bit"),   # the same 8B on an A100: 16-bit
    (70_000_000_000, 15.0, None),     # too big even in 4-bit: refused with advice
    (70_000_000_000, 80.0, "4bit"),
])
def test_quantization_is_chosen_to_fit(params, free, expected):
    assert serve.choose_quantization(params, free) == expected


def test_scratch_releases_are_served_without_a_system_turn():
    s = serve.Server()
    seen = {}

    class Tok:
        def encode_chat(self, convo, add_generation_prompt=False):
            seen["roles"] = [m["role"] for m in convo]
            return [1, 2, 3], [0, 0, 0]

        def sp(self, _):
            return 9

        stop_ids = [9]

        def parse_reply(self, out):
            return {"content": "ok", "tool_calls": []}

        def decode(self, ids):
            return "ok"

    class Model:
        class cfg:
            max_seq_len = 256
            n_emotions = 0

        def generate(self, ids, **kw):
            return []

    s.model, s.tok = Model(), Tok()
    s.release = {"release_id": "sorrel-tiny-scratch@" + "2" * 40, "revision": "2" * 40, "variant": "sorrel-tiny-scratch"}
    out, _ = run(s, {"id": "s1", "messages": [{"role": "system", "content": "a long app prompt"}, {"role": "user", "content": "hi"}]})
    assert out["type"] == "done" and seen["roles"] == ["user"]
