"""HuggingFaceBrain: pure helpers always; a real tiny-model run when TRITMIND_SLOW=1."""
import os

import pytest

from tritmind.brains import Message, ToolCall, ToolSpec
from tritmind.brains.hf_local import StreamSplitter, clean_decoded, shrink_longest, simple_prompt, to_hf_messages, trim_messages

TOOLS = [ToolSpec("calculator", "Do math.", {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]})]


def history():
    call = ToolCall("calculator", {"expression": "2+2"}, id="c1")
    return [
        Message.system("You are Trit."),
        Message.user("what is 2+2?"),
        Message.assistant("", tool_calls=[call], thinking="hmm"),
        Message.tool("4", tool_call_id="c1", name="calculator"),
        Message.assistant("It is 4."),
        Message.user("and this image?", images=["img-a"]),
    ]


def test_to_hf_messages_native_tools_and_images():
    out, images = to_hf_messages(history(), load_image=lambda src: f"PIL({src})")
    assert out[0] == {"role": "system", "content": "You are Trit."}
    assert out[2]["tool_calls"] == [{"type": "function", "function": {"name": "calculator", "arguments": {"expression": "2+2"}}, "id": "c1"}]
    assert out[3]["role"] == "tool" and out[3]["content"] == "4"
    assert out[-1]["content"][0] == {"type": "image"} and out[-1]["content"][-1]["text"] == "and this image?"
    assert images == ["PIL(img-a)"]
    assert all("hmm" not in str(m) for m in out)  # thinking is never replayed


def test_to_hf_messages_text_protocol_merge_system_and_no_vision():
    out, images = to_hf_messages(history(), native_tools=False, tools_prompt="TOOLS HERE", merge_system=True, load_image=None)
    assert out[0]["role"] == "user" and out[0]["content"].startswith("You are Trit.\n\nTOOLS HERE")
    assert "<tool_call>" in out[1]["content"] and out[2]["content"].startswith("<tool_response>")
    assert "can't see images" in out[-1]["content"] and images == []
    out, _ = to_hf_messages([Message.system("only system")])
    assert [m["role"] for m in out] == ["system", "user"]  # Qwen3.5's template needs a user turn


def test_clean_decoded_and_stream_splitter():
    raw = "Let me think</think>\n\nThe answer<|im_end|>\n<|im_start|>user\nhallucinated"
    assert clean_decoded(raw, ["<|im_start|>", "<|im_end|>", "<think>"]) == "Let me think</think>\n\nThe answer"
    pieces = []
    s = StreamSplitter(["<|im_end|>"], assume_open=True)
    for chunk in ["reason", "ing</th", "ink>\n\nHel", "lo<tool_call>{\"x\":1}</tool_call> done<|im_end|>"]:
        pieces += s.feed(chunk)
    pieces += s.flush()
    thinking = "".join(t for kind, t in pieces if kind == "think")
    answer = "".join(t for kind, t in pieces if kind == "text")
    assert thinking == "reasoning" and "Hello" in answer and "tool_call" not in answer and "im_end" not in answer


def test_trimming_helpers():
    msgs = history() + [Message.user("x" * 5000)]
    trimmed = trim_messages(msgs)
    assert trimmed[0].role == "system" and trimmed[1].content == "and this image?"
    assert trim_messages([Message.user("only")]) is None
    shrunk = shrink_longest([Message.user("y" * 4000)])
    assert len(shrunk[0].content) < 2500
    assert "### Assistant:" in simple_prompt([{"role": "user", "content": "hi"}])


@pytest.mark.skipif(not os.environ.get("TRITMIND_SLOW"), reason="set TRITMIND_SLOW=1 to download a tiny model and run it")
def test_tiny_qwen35_end_to_end():
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    Image = pytest.importorskip("PIL.Image")
    from tritmind.brains.hf_local import HuggingFaceBrain

    brain = HuggingFaceBrain("trl-internal-testing/tiny-Qwen3_5ForConditionalGeneration-Think", quantize="4bit", max_new_tokens=24, stream=False)
    assert brain.supports_thinking
    reply = brain.chat([Message.system("Be brief."), Message.user("Say hi.")], thinking=True)
    assert reply.usage["completion_tokens"] > 0 and reply.stop_reason in ("end", "max_tokens", "tool_use")
    img = Image.new("RGB", (64, 48), (200, 30, 30))
    reply = brain.chat([Message.user("What colour is this?", images=[img])], thinking=False)
    assert reply.usage["prompt_tokens"] > 10
    reply = brain.chat(history()[:-1] + [Message.user("again please")], tools=TOOLS, thinking=False)
    assert isinstance(reply.text, str)
    tokens = []
    brain.chat([Message.user("stream something")], on_token=tokens.append)
    brain.close()
