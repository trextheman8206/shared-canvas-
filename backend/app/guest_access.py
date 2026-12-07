"""A regular user may work in their own browser canvas, never on the host desktop."""
from .chats import PHONE_HOST

GUEST_MESSAGE_TYPES = frozenset({"chat", "cancel", "plan_response", "plan_edit", "question_response", "load_tool",
    "tool_ready", "tool_event", "human_patch", "action_patch", "focus", "action_result"})

HOST_EXECUTION = frozenset({"computer", "terminal", "app_hands", "blender_code", "run_python", "check_rust"})


def is_guest(actor: str | None) -> bool:
    return actor not in (None, PHONE_HOST)


def guest_tool_denied(name: str) -> bool:
    return name in HOST_EXECUTION or name.startswith("mcp__")
