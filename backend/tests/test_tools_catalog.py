"""Sample canvas tools: each one registers, ships a manifest the AI can read, and the offline mock
model drives it with the right functions."""
import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.gateway.mock import MockProvider  # noqa: E402
from app.tools import ToolRegistry  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
mock = MockProvider("mock", {"latency": 0})


def plan(text: str, state: dict, manifest: dict) -> list:
    system = f"<manifest>{json.dumps(manifest)}</manifest><workspace_state>{json.dumps(state)}</workspace_state>"
    tools = [{"name": n} for n in ("update_element", "delete_element", "invoke_action")]
    res = asyncio.run(mock.chat_completion([{"role": "system", "content": system}, {"role": "user", "content": text}], tools))
    return [(c.name, c.arguments) for c in res.tool_calls]


def manifest_of(tool_file: str) -> dict:
    """Pull the MANIFEST object literal out of a sample tool (they are plain JSON-ish JS objects)."""
    src = (ROOT / "sample_tools" / tool_file).read_text("utf-8")
    assert "CW.ready(MANIFEST" in src and "agent" in src.lower()
    actions = dict(re.findall(r"\n\s{4}(\w+): \{ description: \"([^\"]+)\"", src))
    return {"name": re.search(r'name: "([^"]+)"', src).group(1), "actions": actions}


def test_catalog():
    reg = ToolRegistry(ROOT / "data" / "tools", ROOT / "sample_tools")
    names = {t["id"]: t["name"] for t in reg.list() if t.get("builtin")}
    assert names["sample-notes"] == "Notes" and names["sample-kanban"] == "Kanban board"
    # every built-in tool carries a gallery icon and a one-line description
    for t in (t for t in reg.list() if t.get("builtin")):
        assert t["icon"] != "🧩" and 10 < len(t["description"]) <= 200, t
    assert {t["id"]: t["icon"] for t in reg.list()}["sample-planner"] == "📅"
    from app.tools import _meta  # noqa: E402
    assert _meta('<script>const M = {description: "Draws things. Many things."}</script>') == {"icon": "🧩", "description": "Draws things.", "kind": "html"}
    html = reg.html("sample-notes")
    assert html.index("window.CW") < html.index("CW.ready(MANIFEST")  # SDK injected before the tool's code

    notes = manifest_of("notes.html")
    assert set(notes["actions"]) == {"new_note", "append", "search", "export_note"}
    state = {"note:welcome": {"title": "Welcome", "body": "hi"}, "active": "note:welcome"}
    assert plan("write a note called Groceries saying - eggs", state, notes) == [
        ("invoke_action", {"name": "new_note", "args": {"title": "Groceries", "body": "- eggs"}})]
    assert plan("append - milk to Groceries", state, notes) == [
        ("invoke_action", {"name": "append", "args": {"note": "Groceries", "text": "- milk"}})]
    assert plan("search notes for eggs", state, notes) == [
        ("invoke_action", {"name": "search", "args": {"query": "eggs"}})]
    # kanban rules must not leak into other tools
    assert plan("add buy milk", state, notes) == []

    checklist = manifest_of("checklist.html")
    assert names["sample-checklist"] == "Checklist"
    assert set(checklist["actions"]) == {"add_items", "complete", "clear_done", "sort"}
    cstate = {"title": "Week", "item:eggs": {"text": "Buy eggs", "done": False}}
    assert plan("add eggs, milk and bread", cstate, checklist) == [
        ("invoke_action", {"name": "add_items", "args": {"items": ["eggs", "milk", "bread"]}})]
    assert plan("check off eggs", cstate, checklist) == [("invoke_action", {"name": "complete", "args": {"item": "eggs"}})]
    assert plan("the report is done", cstate, checklist) == [
        ("invoke_action", {"name": "complete", "args": {"item": "the report"}})]
    assert plan("sort the list by priority", cstate, checklist) == [("invoke_action", {"name": "sort", "args": {"by": "priority"}})]
    assert plan("clear completed", cstate, checklist) == [("invoke_action", {"name": "clear_done", "args": {}})]

    table = manifest_of("table.html")
    assert names["sample-table"] == "Table"
    assert set(table["actions"]) == {"set_cell", "fill", "add_row", "add_column", "sort_by", "import_csv", "export_csv"}
    tstate = {"title": "Budget", "cols": 4, "rows": 6, "cell:A1": "Item"}
    assert plan("set B3 to 50", tstate, table) == [
        ("invoke_action", {"name": "set_cell", "args": {"cell": "B3", "value": "50"}})]
    assert plan("put c2 = =SUM(B2:B4)", tstate, table) == [
        ("invoke_action", {"name": "set_cell", "args": {"cell": "C2", "value": "=SUM(B2:B4)"}})]
    assert plan("add a row with Taxi, 30, 1", tstate, table) == [
        ("invoke_action", {"name": "add_row", "args": {"values": ["Taxi", "30", "1"]}})]
    assert plan("add a column called Notes", tstate, table) == [
        ("invoke_action", {"name": "add_column", "args": {"header": "Notes"}})]
    assert plan("sort by Total descending", tstate, table) == [
        ("invoke_action", {"name": "sort_by", "args": {"column": "Total", "descending": True}})]
    assert plan("sort the table by Item", tstate, table) == [
        ("invoke_action", {"name": "sort_by", "args": {"column": "Item", "descending": False}})]

    timer = manifest_of("timer.html")
    assert names["sample-timer"] == "Timers"
    assert set(timer["actions"]) == {"add_timer", "start", "pause", "reset", "list"}
    tm = {"timer:tea": {"label": "Tea", "kind": "countdown", "duration": 240}}
    add = lambda **a: [("invoke_action", {"name": "add_timer", "args": a})]  # noqa: E731
    assert plan("set a 10 minute tea timer", tm, timer) == add(label="Tea", duration="10m")
    assert plan("start a 25 min timer for focus", tm, timer) == add(label="Focus", duration="25m")
    assert plan("timer for 90 seconds called eggs", tm, timer) == add(label="Eggs", duration="90s")
    assert plan("set a timer for 2 hours", tm, timer) == add(label="", duration="2h")
    assert plan("start a pomodoro", tm, timer) == add(kind="pomodoro")
    assert plan("start a stopwatch", tm, timer) == add(kind="stopwatch", label="")
    assert plan("pause the tea timer", tm, timer) == [("invoke_action", {"name": "pause", "args": {"timer": "tea"}})]
    assert plan("resume tea", tm, timer) == [("invoke_action", {"name": "start", "args": {"timer": "tea"}})]
    assert plan("reset", tm, timer) == [("invoke_action", {"name": "reset", "args": {"timer": ""}})]
    assert plan("how long is left?", tm, timer) == [("invoke_action", {"name": "list", "args": {}})]

    calc = manifest_of("calculator.html")
    assert names["sample-calculator"] == "Calculator"
    assert set(calc["actions"]) == {"calculate", "convert", "clear_history"}
    cs = {"display": "", "calc:1": {"expr": "1+1", "result": "2"}}
    calc_of = lambda e: [("invoke_action", {"name": "calculate", "args": {"expression": e}})]  # noqa: E731
    assert plan("what is 15% of 80?", cs, calc) == calc_of("15% of 80")
    assert plan("(12+8)*3", cs, calc) == calc_of("(12+8)*3")
    assert plan("calculate sqrt(144) + 2^3", cs, calc) == calc_of("sqrt(144) + 2^3")
    assert plan("convert 72 F to C", cs, calc) == [
        ("invoke_action", {"name": "convert", "args": {"value": 72.0, "from": "F", "to": "C"}})]
    assert plan("10 km in miles", cs, calc) == [
        ("invoke_action", {"name": "convert", "args": {"value": 10.0, "from": "km", "to": "miles"}})]
    assert plan("clear the history", cs, calc) == [("invoke_action", {"name": "clear_history", "args": {}})]
    # the mock reads the tool's answer back to the user
    done = asyncio.run(mock.chat_completion([
        {"role": "user", "content": "what is 15% of 80?"},
        {"role": "tool", "content": json.dumps({"ok": True, "result": {"answer": "15% of 80 = 12", "result": "12"}})}], []))
    assert done.content == "15% of 80 = 12", done.content

    board = manifest_of("whiteboard.html")
    assert names["sample-whiteboard"] == "Whiteboard"
    assert set(board["actions"]) == {"add_sticky", "resize_sticky", "connect", "add_shape", "arrange_grid", "clear", "list", "look", "flowchart"}
    ws = {"sticky:ideas": {"text": "Ideas", "x": 60, "y": 60, "color": "yellow"}}
    act = lambda n, **a: [("invoke_action", {"name": n, "args": a})]  # noqa: E731
    assert plan("add stickies: ideas, risks and next steps", ws, board) == act("add_sticky", items=["ideas", "risks", "next steps"])
    assert plan("add a pink sticky saying Call Sam", ws, board) == act("add_sticky", text="Call Sam", color="pink")
    assert plan("connect ideas to risks", ws, board) == act("connect", **{"from": "ideas", "to": "risks"})
    assert plan("draw a red circle labelled Goal", ws, board) == act("add_shape", type="ellipse", text="Goal", color="red")
    assert plan("draw a box", ws, board) == act("add_shape", type="rect", text="", color="purple")
    assert plan("arrange the notes in 3 columns", ws, board) == act("arrange_grid", columns=3)
    assert plan("tidy up", ws, board) == act("arrange_grid")
    assert plan("clear the board", ws, board) == act("clear")
    assert plan("what's on the board?", ws, board) == act("list")

    planner = manifest_of("planner.html")
    assert names["sample-planner"] == "Planner"
    assert set(planner["actions"]) == {"add_event", "move_event", "delete_event", "list_day", "show_week"}
    ps = {"week": "2026-10-26", "event:standup": {"title": "Team stand-up", "date": "2026-10-28", "start": "09:30"}}
    assert plan("add dentist on friday at 3pm", ps, planner) == act("add_event", title="Dentist", date="friday", start="3pm")
    assert plan("schedule a meeting called Design sync tomorrow from 2pm to 3:30pm", ps, planner) == act(
        "add_event", title="Design sync", date="tomorrow", start="2pm", end="3:30pm")
    assert plan("add Holiday on Nov 9", ps, planner) == act("add_event", title="Holiday", date="Nov 9")
    assert plan("book gym", ps, planner) == act("add_event", title="Gym", date="today")
    assert plan("move dentist to monday at 10am", ps, planner) == act("move_event", event="dentist", date="monday", start="10am")
    assert plan("reschedule the stand-up to 11:15", ps, planner) == act("move_event", event="stand-up", start="11:15")
    assert plan("what's on tomorrow?", ps, planner) == act("list_day", date="tomorrow")
    assert plan("what do I have", ps, planner) == act("list_day", date="today")
    assert plan("cancel the dentist", ps, planner) == act("delete_event", event="dentist")
    assert plan("show next week", ps, planner) == act("show_week", date="in 1 week")
    print("tool catalog: all checks pass")


if __name__ == "__main__":
    test_catalog()
