from typing import Optional

import pytest

from tritmind.memory import MemoryStore
from tritmind.sandbox import Sandbox
from tritmind.tools import ToolRegistry, ToolResult, build_default_tools, html_to_text, parse_duckduckgo_html, safe_eval_math, schema_from_function


def sample(name: str, count: int = 3, ratio: Optional[float] = None, tags: list[str] | None = None, flag: bool = False) -> str:
    """Make a greeting.

    Args:
        name: Who to greet.
        count: How many times
            (continued line).
        ratio: A ratio.
    """
    return f"{name}x{count}"


def test_schema_inference():
    desc, schema = schema_from_function(sample)
    assert desc == "Make a greeting."
    props = schema["properties"]
    assert props["name"] == {"type": "string", "description": "Who to greet."}
    assert props["count"]["type"] == "integer" and props["count"]["default"] == 3 and "continued" in props["count"]["description"]
    assert props["ratio"]["type"] == "number" and props["tags"]["type"] == "array" and props["flag"]["type"] == "boolean"
    assert schema["required"] == ["name"]


def test_registry_validation_coercion_and_errors():
    reg = ToolRegistry()
    reg.register(sample)

    @reg.register(name="boom")
    def explode() -> str:
        """Always fails."""
        raise RuntimeError("kaboom")

    assert reg.call("sample", {"name": "a", "count": "2", "junk": 1}).content.startswith("ax2")
    assert "ignored unknown" in reg.call("sample", {"name": "a", "junk": 1}).content
    missing = reg.call("sample", {})
    assert not missing.ok and "missing required" in missing.content
    unknown = reg.call("nope", {})
    assert not unknown.ok and "sample" in unknown.content
    err = reg.call("boom")
    assert not err.ok and "RuntimeError: kaboom" in err.content
    assert reg.call("sample", '{"name": "j"}').ok  # JSON string arguments work too
    assert [s.name for s in reg.specs()] == ["sample", "boom"]


def test_permissions():
    asked = []
    reg = ToolRegistry(confirm=lambda q: asked.append(q) or False)
    reg.register(lambda: "ran", name="danger", dangerous=True)
    reg.register(lambda: "ran", name="writer", side_effects=True)
    assert not reg.call("danger").ok and asked
    assert reg.call("writer").ok  # side effects run normally...
    assert not reg.call("writer", cautious=True).ok  # ...but ask first when the AI is afraid
    no_human = ToolRegistry(confirm=None)
    no_human.register(lambda: "ran", name="danger", dangerous=True)
    assert not no_human.call("danger").ok


def test_safe_eval_math():
    assert safe_eval_math("2+3*4") == 14
    assert safe_eval_math("sqrt(16) + factorial(5)") == 124
    assert abs(safe_eval_math("sin(pi/2)") - 1) < 1e-9
    assert safe_eval_math("2^10") == 1024
    for bad in ("__import__('os')", "(1).real", "open('x')", "9**999999", "factorial(5000)", "[x for x in range(3)]"):
        with pytest.raises((ValueError, SyntaxError)):
            safe_eval_math(bad)


def test_html_and_search_parsing():
    title, text = html_to_text("<html><head><title>Hi there</title><style>x{}</style></head><body><h1>Big</h1><p>One &amp; two</p>"
                               "<script>alert(1)</script><ul><li>a</li><li>b</li></ul></body></html>")
    assert title == "Hi there" and "One & two" in text and "alert" not in text and "- a" in text
    page = (
        '<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpy&rut=x">Python <b>tips</b></a>'
        '<a class="result__snippet" href="#">Learn <b>list</b> comprehensions</a></div>'
        '<div class="result"><a class="result__a" href="https://docs.python.org/">Docs</a><div class="result__snippet">Official docs</div></div>'
    )
    results = parse_duckduckgo_html(page)
    assert results[0] == {"title": "Python tips", "url": "https://example.com/py", "snippet": "Learn list comprehensions"}
    assert results[1]["url"] == "https://docs.python.org/"


class FakeAgent:
    def __init__(self, tmp_path):
        self.sandbox = Sandbox(str(tmp_path / "ws"), timeout=20)
        self.memory = MemoryStore(None)
        self.confirm = lambda q: False
        self.log = None
        self.emotions = None

    def look(self, image, question):
        return f"saw {image} for {question}"

    def think(self, question, depth=2):
        return type("T", (), {"answer": f"answer to {question}", "confidence": 1})()


def test_default_tools(tmp_path):
    agent = FakeAgent(tmp_path)
    reg = build_default_tools(agent)
    assert {"run_python", "run_shell", "write_file", "read_file", "list_files", "calculator", "remember", "recall"} <= set(reg.names())
    assert "take_screenshot" not in reg.names()
    ran = reg.call("run_python", {"code": "print(40 + 2)"})
    assert ran.ok and ran.content.split("--- stdout ---")[1].strip() == "42"
    assert reg.call("write_file", {"path": "notes/a.txt", "content": "hello"}).ok
    assert reg.call("read_file", {"path": "notes/a.txt"}).content == "hello"
    assert "notes/" in reg.call("list_files", {}).content
    outside = reg.call("read_file", {"path": str(tmp_path / "secret.txt")})
    assert not outside.ok and "permission" in outside.content
    assert reg.call("remember", {"note": "the user likes tabs", "tags": "style, user"}).ok
    assert "likes tabs" in reg.call("recall", {"query": "tabs"}).content
    assert "saw" in reg.call("look_at_image", {"image": "x.png"}).content
    assert "confidence: high" in reg.call("think_deeply", {"question": "q", "depth": "3"}).content
    assert "not available" in reg.call("watch_video", {"source": "x"}).content
    assert reg.call("calculator", {"expression": "6*7"}).content == "42"


def test_tool_result_passthrough():
    reg = ToolRegistry()
    reg.register(lambda: ToolResult("img", True, "ok", images=["a.png"]), name="img")
    res = reg.call("img")
    assert res.images == ["a.png"]
