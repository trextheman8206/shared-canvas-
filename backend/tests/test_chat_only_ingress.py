"""Exercise actual ingress functions with synthetic identity and no chat files."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import asyncio

MAIN = Path(__file__).resolve().parents[1] / "app" / "main.py"


def fixture():
    active = {"demo-child": {"chat_only": True}}
    agent = SimpleNamespace(cancel=Mock(), answer_question=Mock(return_value=False))
    hub = SimpleNamespace(send=AsyncMock(), to_actor=AsyncMock(), broadcast=AsyncMock())
    def set_rule(actor, body):
        active[actor] = {"chat_only": body.get("chat_only", False)}
        return active[actor]
    sandbox = {
        "is_guest": lambda actor: actor not in (None, "owner-phone"),
        "GUEST_MESSAGE_TYPES": {"chat", "cancel", "tool_event", "plan_response"},
        "together": SimpleNamespace(rule=lambda actor:active.get(actor, {}), set_rule=set_rule),
        "agent":agent, "hub":hub, "tell":AsyncMock(),
        "commands":SimpleNamespace(is_command=lambda text:text.startswith("/"), run=AsyncMock()),
        "_person_view":lambda actor:active.get(actor, {}),
        "handle_user_canvas":AsyncMock(), "_receive_chat":AsyncMock(),
        "app":SimpleNamespace(post=lambda _path: (lambda f:f)),
    }
    syntax=ast.parse(MAIN.read_text(encoding="utf-8"))
    functions={"handle_chat_text","handle","person_ai_change"}
    compile_target=ast.Module(body=[f for f in syntax.body if isinstance(f,ast.AsyncFunctionDef) and f.name in functions],type_ignores=[])
    exec(compile(compile_target, str(MAIN), "exec"), sandbox)
    return sandbox


def test_commands_and_attachments_get_no_action():
    z=fixture()
    asyncio.run(z["handle_chat_text"]("/demo launch", actor_id="demo-child", human=True))
    asyncio.run(z["handle_chat_text"]("hello", actor_id="demo-child", opts={"attachments":["demo-file"]}, human=True))
    assert z["tell"].await_count==2
    z["commands"].run.assert_not_awaited()
    z["hub"].broadcast.assert_not_awaited()
    z["agent"].answer_question.assert_not_called()


def test_tools_block_but_chat_cancel_and_other_users_still_pass():
    z=fixture()
    asyncio.run(z["handle"]("client", {"type":"tool_event"}, "demo-child"))
    z["hub"].send.assert_awaited_once()
    z["handle_user_canvas"].assert_not_awaited()
    asyncio.run(z["handle"]("client", {"type":"tool_event"}, "other-demo"))
    z["handle_user_canvas"].assert_awaited_once()
    asyncio.run(z["handle"]("client", {"type":"chat","text":"hello"}, "demo-child"))
    z["_receive_chat"].assert_awaited_once()
    asyncio.run(z["handle"]("client", {"type":"cancel"}, "demo-child"))
    z["agent"].cancel.assert_called_once_with("demo-child")


def test_enabling_cancels_existing_turn_only_once():
    z=fixture()
    asyncio.run(z["person_ai_change"]("other-demo",{"chat_only":True}))
    asyncio.run(z["person_ai_change"]("other-demo",{"chat_only":True}))
    z["agent"].cancel.assert_called_once_with("other-demo")
