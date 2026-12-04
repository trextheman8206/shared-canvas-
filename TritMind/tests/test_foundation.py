"""Tests for the foundation: trits, text utils, tool-call parsing, the scripted brain, sandbox and memory."""
import os
import random
import sys

import pytest

from tritmind import trits as T
from tritmind.brains import BrainReply, Message, ScriptedBrain, ToolCall, ToolSpec, parse_tool_calls
from tritmind.brains.toolparse import coerce_value, render_tool_call, render_tools_prompt
from tritmind.memory import BM25Index, MemoryStore, detect_tags, tokenize
from tritmind.sandbox import BLOCK, CONFIRM, OK, Sandbox, check_code_safety, check_command_safety
from tritmind.textutil import extract_code, extract_json, short_id, strip_thinking, truncate


# --------------------------------------------------------------------------- trits
def test_quantize_and_hysteresis():
    assert [T.quantize(x) for x in (-0.9, -0.2, 0.0, 0.34, 1.0)] == [-1, 0, 0, 1, 1]
    assert T.quantize_hysteresis(0.3, previous=1) == 1  # stays on above exit
    assert T.quantize_hysteresis(0.1, previous=1) == 0
    assert T.quantize_hysteresis(0.3, previous=0) == 0  # needs > enter to switch on
    assert T.quantize_hysteresis(-0.5, previous=1) == -1


def test_kleene_logic_tables():
    for a in T.TRITS:
        assert T.t_not(T.t_not(a)) == a
        for b in T.TRITS:
            assert T.t_and(a, b) == min(a, b)
            assert T.t_or(a, b) == max(a, b)
            assert T.t_implies(a, b) == T.t_or(T.t_not(a), b)
            assert T.t_consensus(a, b) == (a if a == b else 0)
    assert T.t_xor(1, -1) == 1 and T.t_xor(1, 1) == -1 and T.t_xor(0, 1) == 0


@pytest.mark.parametrize("n", [0, 1, -1, 2, 5, -5, 13, 40, -41, 12345, -99999])
def test_balanced_ternary_roundtrip(n):
    trits = T.int_to_trits(n)
    assert all(t in T.TRITS for t in trits)
    assert T.trits_to_int(trits) == n
    assert T.bt_str_to_int(T.int_to_bt_str(n)) == n


def test_ripple_carry_adder_matches_integers():
    rng = random.Random(7)
    for _ in range(300):
        a, b = rng.randint(-5000, 5000), rng.randint(-5000, 5000)
        assert T.trits_to_int(T.add_trits(T.int_to_trits(a), T.int_to_trits(b))) == a + b


def test_pack_unpack():
    rng = random.Random(1)
    trits = [rng.choice(T.TRITS) for _ in range(103)]
    packed = T.pack_trits(trits)
    assert len(packed) == 21
    assert T.unpack_trits(packed, 103) == trits


def test_tritvector_ops():
    names = ["joy", "calm", "trust"]
    v = T.TritVector([1, 0, -1], names)
    w = T.TritVector.from_str("+-+", names)
    assert v["joy"] == 1 and str(v) == "+0-" and (-v).to_str() == "-0+"
    assert (v & w).to_str() == "+--" and (v | w).to_str() == "+0+"
    assert v.consensus(w).to_str() == "+00"
    assert v.dot(w) == 0 and v.hamming(w) == 2
    assert T.TritVector.from_int(v.to_int(), 3, names) == v
    with pytest.raises(ValueError):
        T.TritVector([2])


# --------------------------------------------------------------------------- text utils
def test_extract_code_and_json():
    text = "Here:\n```python\ndef f():\n    return 1\n```\nand\n```\nx\n```"
    assert extract_code(text).startswith("def f()")
    assert extract_json('Sure! ```json\n{"a": 1, "b": [1,2,],}\n```') == {"a": 1, "b": [1, 2]}
    assert extract_json("score: {'score': 7, 'ok': True}") == {"score": 7, "ok": True}
    assert extract_json("no json here", default="x") == "x"
    assert extract_json('{"a": true, "b": null}') == {"a": True, "b": None}


def test_strip_thinking_variants():
    assert strip_thinking("<think>hmm</think>\n\nAnswer") == ("Answer", "hmm")
    assert strip_thinking("hmm, let me see\n</think>\n\nAnswer") == ("Answer", "hmm, let me see")
    assert strip_thinking("still thinking...", assume_open=True) == ("", "still thinking...")
    assert strip_thinking("plain") == ("plain", "")


def test_truncate_and_ids():
    s = "x" * 10_000
    out = truncate(s, 1000, 200)
    assert len(out) < 1100 and "characters cut" in out
    assert short_id("a_") != short_id("a_")


# --------------------------------------------------------------------------- tool parsing
TOOLS = [
    ToolSpec("run_python", "run code", {"type": "object", "properties": {"code": {"type": "string"}, "timeout": {"type": "integer"}}, "required": ["code"]}),
    ToolSpec("calculator", "math", {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}),
]


def test_parse_qwen35_xml_tool_call_with_coercion():
    text = (
        "Let me run it.\n\n<tool_call>\n<function=run_python>\n<parameter=code>\nfor i in range(3):\n    print(i)\n"
        "</parameter>\n<parameter=timeout>\n10\n</parameter>\n</function>\n</tool_call>"
    )
    clean, calls = parse_tool_calls(text, TOOLS)
    assert clean == "Let me run it."
    assert len(calls) == 1 and calls[0].name == "run_python"
    assert calls[0].arguments == {"code": "for i in range(3):\n    print(i)", "timeout": 10}


def test_parse_hermes_json_and_multiple_calls():
    text = '<tool_call>\n{"name": "calculator", "arguments": {"expression": "2+2"}}\n</tool_call>\n<tool_call>\n{"name": "calculator", "arguments": "{\\"expression\\": \\"3*3\\"}"}\n</tool_call>'
    clean, calls = parse_tool_calls(text, TOOLS)
    assert clean == "" and [c.arguments["expression"] for c in calls] == ["2+2", "3*3"]


def test_parse_truncated_and_loose_json():
    _, calls = parse_tool_calls("<tool_call>\n<function=calculator>\n<parameter=expression>\n1+1", TOOLS)
    assert calls and calls[0].arguments == {"expression": "1+1"}
    _, calls = parse_tool_calls('I will use ```json\n{"tool": "calculator", "arguments": {"expression": "5"}}\n```', TOOLS)
    assert calls and calls[0].name == "calculator"
    # ordinary JSON answers are not tool calls
    clean, calls = parse_tool_calls('{"name": "Bob", "arguments": {}}', TOOLS)
    assert calls == []


def test_coerce_and_render():
    assert coerce_value("3", {"type": "integer"}) == 3
    assert coerce_value("true", {"type": "boolean"}) is True
    assert coerce_value('["a"]', {"type": "array"}) == ["a"]
    assert coerce_value("hi", None) == "hi"
    rendered = render_tool_call(ToolCall("calculator", {"expression": "1"}))
    assert parse_tool_calls(rendered, TOOLS)[1][0].arguments == {"expression": "1"}
    assert "<tools>" in render_tools_prompt(TOOLS)


# --------------------------------------------------------------------------- scripted brain
def test_scripted_brain_rules_queue_default():
    brain = ScriptedBrain(replies=["first", "<think>hmm</think>second"], default="dflt", rules=[(r"magic word", "rule hit")])
    assert brain.complete("hello") == "first"
    reply = brain.chat([Message.user("again")])
    assert reply.text == "second" and reply.thinking == "hmm"
    assert brain.complete("say the magic word") == "rule hit"
    assert brain.complete("anything") == "dflt"
    tool_reply = ScriptedBrain(['<tool_call>{"name": "calculator", "arguments": {"expression": "1"}}</tool_call>']).chat([Message.user("x")], TOOLS)
    assert tool_reply.stop_reason == "tool_use" and tool_reply.tool_calls[0].name == "calculator"
    assert ScriptedBrain(['```json\n{"a": 1}\n```']).ask_json("give json") == {"a": 1}
    assert isinstance(ScriptedBrain([BrainReply(text="x")]).chat([Message.user("y")]), BrainReply)


# --------------------------------------------------------------------------- sandbox
def test_safety_classifier():
    assert check_command_safety("rm -rf /")[0] == BLOCK
    assert check_command_safety("rm -rf ./build")[0] == CONFIRM
    assert check_command_safety("ls -la")[0] == OK
    assert check_command_safety("format C:")[0] == BLOCK
    assert check_code_safety("import os\nos.system('rm -rf /')")[0] == BLOCK
    assert check_code_safety("print('hello')")[0] == OK


def test_sandbox_runs_python_and_tests(tmp_path):
    sb = Sandbox(str(tmp_path / "ws"), timeout=20)
    res = sb.run_python("print(6 * 7)")
    assert res.ok and res.stdout.strip() == "42"
    bad = sb.run_python("x = [1]\nprint(x[3])")
    assert not bad.ok and "IndexError" in bad.stderr
    passed = sb.run_tests("def add(a, b):\n    return a + b\n", "def test_add():\n    assert add(2, 3) == 5\n")
    assert passed.ok and "1 passed" in passed.stdout
    failed = sb.run_tests("def add(a, b):\n    return a - b\n", "def test_add():\n    assert add(2, 3) == 5\n")
    assert not failed.ok and "AssertionError" in failed.stderr


def test_sandbox_timeout_and_gate(tmp_path):
    sb = Sandbox(str(tmp_path / "ws"), timeout=2)
    res = sb.run_python("import time\ntime.sleep(30)")
    assert res.timed_out and not res.ok
    blocked = sb.run_shell("rm -rf /")
    assert blocked.returncode == 126 and "Blocked" in blocked.stderr
    asked = []
    sb.confirm = lambda q: asked.append(q) or False
    declined = sb.run_shell("rm -rf ./nothing_here")
    assert declined.returncode == 126 and asked
    with pytest.raises(PermissionError):
        sb.path("../outside.txt")


# --------------------------------------------------------------------------- memory
def test_tokenize_and_bm25():
    assert "camel" in tokenize("parseCamelCase") and "parse_camel_case" in tokenize("parse_camel_case")
    idx = BM25Index()
    idx.add("a", "flask route returns json")
    idx.add("b", "pygame sprite collision")
    assert idx.search("flask json")[0][0] == "a"
    idx.remove("a")
    assert all(doc != "a" for doc, _ in idx.search("flask"))


def test_memory_store_persistence_and_ranking(tmp_path):
    store = MemoryStore(str(tmp_path))
    a = store.add("lesson", "Always close files: use 'with open(...)'", tags=["file-io"], strength=0.5)
    b = store.add("lesson", "Flask routes must return a response object or string", tags=["web-backend"], salience=0.9)
    store.add("knowledge", "List comprehensions are faster than loops for simple maps")
    again = store.add("lesson", "Always close files: use 'with open(...)'", tags=["python"])
    assert again.id == a.id and again.uses == 1 and "python" in again.tags
    hits = store.search("flask route return", kind="lesson", tags=["web-backend"])
    assert hits[0][0].id == b.id
    store.reinforce(a.id)
    reloaded = MemoryStore(str(tmp_path))
    assert len(reloaded) == 3 and reloaded.get(a.id).strength > 0.5
    assert reloaded.delete(b.id) and len(reloaded) == 2


def test_detect_tags():
    tags = detect_tags("make a flask api that stores users in sqlite", "import flask\nimport sqlite3\n")
    assert {"web-backend", "database", "lib:flask", "lib:sqlite3", "python"} <= set(tags)
    assert "game" in detect_tags("a snake game with pygame")
