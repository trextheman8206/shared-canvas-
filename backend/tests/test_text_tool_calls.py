"""Recovery of tool calls that local models write as JSON in the message text."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.gateway.openai_compat import calls_from_text  # noqa: E402

NAMES = {"update_element", "delete_element"}
OBJ = json.dumps({"name": "update_element", "arguments": {"id": "card:a", "value": {"title": "A"}}})


def test_recovers_common_shapes():
    cases = {
        "single": (OBJ, 1),
        "back-to-back (Qwen2.5-Coder)": (f"{OBJ}\n\n{OBJ}\n\n{OBJ}", 3),
        "list": (f"[{OBJ}, {OBJ}]", 2),
        "fenced": (f"Sure:\n```json\n{OBJ}\n```", 1),
        "tagged": (f"<tool_call>{OBJ}</tool_call>", 1),
        "xml fence + <tools> (Qwen2.5-Coder)": (f"```xml\n<tools>\n  {OBJ}\n  {OBJ}\n</tools>\n```", 2),
        "prose around it": (f"Moving it now. {OBJ} Done!", 1),
        "plain prose": ("I moved the card.", 0),
        "unknown tool is ignored": (OBJ.replace("update_element", "rm_rf"), 0),
    }
    for label, (text, expected) in cases.items():
        calls = calls_from_text(text, NAMES)
        assert len(calls) == expected, f"{label}: got {len(calls)}"
        assert all(c.arguments["id"] == "card:a" for c in calls)
    print("text tool-call parser: all cases pass")


if __name__ == "__main__":
    test_recovers_common_shapes()
