import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent import active_canvas_intent, code_canvas_target, match_canvas_intent, needs_computer  # noqa: E402
from app.gateway.anthropic import AnthropicProvider  # noqa: E402
from app.gateway.openai_compat import api_reasoning_effort  # noqa: E402
from app.settings import Settings, THINKING_MODES  # noqa: E402
from app.state import Workspace  # noqa: E402


TOOLS = [
    {"id": "sample-timer", "name": "Timers",
     "description": "Countdowns, stopwatches and pomodoro cycles with a chime when time is up."},
    {"id": "sample-notes", "name": "Notes", "description": "Markdown notes with live preview and search."},
]
TIMER_MANIFEST = {
    "name": "Timers",
    "description": "Countdown timers, stopwatches and pomodoro cycles.",
    "actions": {
        "add_timer": {"description": "Create a timer or stopwatch."},
        "start": {"description": "Start or resume a timer."},
        "pause": {"description": "Pause a running timer."},
        "list": {"description": "List every timer with its time left."},
    },
}


def test_canvas_tasks_do_not_request_desktop_control():
    assert match_canvas_intent("start a stopwatch", TOOLS)["id"] == "sample-timer"
    assert needs_computer("start a stopwatch", TOOLS) is False
    assert active_canvas_intent("pause it", TIMER_MANIFEST, {"timer:tea": {}})
    assert active_canvas_intent("how long is left?", TIMER_MANIFEST, {"timer:tea": {}})
    assert needs_computer("click the Done column and clear it", TOOLS) is False
    assert needs_computer("click the search button and look up Cyberpunk", TOOLS) is True
    assert needs_computer("open Netflix", TOOLS) is True


def test_thinking_modes_are_validated_and_saved():
    path = Path(__file__).resolve().parent / "test-thinking-settings.json"
    settings = Settings(path)
    try:
        assert settings.get("thinking") == "medium"
        assert settings.describe()["thinking_modes"] == THINKING_MODES
        settings.update({"thinking": "off"})
        assert Settings(settings.path).get("thinking") == "off"
        try:
            settings.update({"thinking": "turbo"})
            raise AssertionError("invalid thinking mode should fail")
        except ValueError:
            pass
    finally:
        path.unlink(missing_ok=True)


def test_code_target_distinguishes_the_builtin_editor_from_desktop_and_prose():
    code = {"id": "sample-code", "name": "Code"}
    tools = [*TOOLS, code]
    ws = Workspace()
    assert code_canvas_target("Use the coding tool to make a small app", "", tools, ws) is code
    assert code_canvas_target("Build a game", "html:sample-code", tools, ws) is code
    assert code_canvas_target("Open Visual Studio Code", "", tools, ws) is None
    assert needs_computer("Open Visual Studio Code", tools)
    assert code_canvas_target("Write a code of conduct", "", tools, ws) is None
    ws.load_tool(code)
    assert code_canvas_target("Make a calculator", "", tools, ws) is code
    assert code_canvas_target("Click the Run button in my desktop", "", tools, ws) is None


def test_provider_reasoning_controls_are_model_aware():
    openai = "https://api.openai.com/v1"
    google = "https://generativelanguage.googleapis.com/v1beta/openai"
    assert api_reasoning_effort(openai, "gpt-5.5", "off") == "none"
    assert api_reasoning_effort(openai, "gpt-5.5", "extra") == "xhigh"
    assert api_reasoning_effort(openai, "gpt-4o", "max") is None
    assert api_reasoning_effort(google, "gemini-2.5-flash", "off") == "none"
    assert api_reasoning_effort(google, "gemini-3.5-flash", "off") == "low"

    provider = AnthropicProvider("anthropic", {"model": "claude-sonnet-5-5"})
    provider.thinking_mode = "max"
    body = provider._body([])
    assert body["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert body["output_config"] == {"effort": "max"}
    provider.thinking_mode = "off"
    assert provider._body([])["thinking"] == {"type": "between_tools"}
    old_sonnet = AnthropicProvider("anthropic", {"model": "claude-sonnet-4-6"})
    old_sonnet.thinking_mode = "off"
    assert "thinking" not in old_sonnet._body([])
    assert api_reasoning_effort(google, "gemini-3.8-flash", "off") == "low"


if __name__ == "__main__":
    test_canvas_tasks_do_not_request_desktop_control()
    test_thinking_modes_are_validated_and_saved()
    test_provider_reasoning_controls_are_model_aware()
    print("routing and thinking settings: ok")
