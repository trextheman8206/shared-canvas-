"""Suggestions while you type, and ⚡ one-shot actions (app/intent.py)."""
import asyncio

from app.intent import Intents


class Home:
    def configured(self):
        return True

    async def run(self, args):
        return {"ok": True, "devices": [{"name": "Kitchen Light"}, {"name": "Office Lamp"}]}


class Agent:
    smart_home = Home()
    busy = False

    def __init__(self):
        self.calls, self.statuses = [], []

    async def _execute(self, call):
        self.calls.append((call.name, call.arguments))
        return {"ok": True, "result": "84% charging"}, None

    async def _set_status(self, status, detail=""):
        self.statuses.append(status)


def read(intents, text):
    return asyncio.run(intents.read(text))


def make():
    return Intents(Agent(), lambda: ["Kanban", "Notes", "Checklist"])


def test_a_complete_reminder_is_ready_to_run():
    found = read(make(), "remind me to stretch at 7pm every weekday")["ready"]
    assert found["tool"] == "schedule_task" and found["args"] == {"action": "add", "prompt": "Remind them to stretch.", "when": "7pm", "repeat": "weekdays"}


def test_a_reminder_with_no_time_offers_times_and_isnt_run():
    found = read(make(), "remind me to stretch")
    assert found["ready"] is None and "in 20 minutes" in [c["label"] for c in found["chips"]]


def test_only_real_names_are_suggested_and_run():
    intents = make()
    assert [c["label"] for c in read(intents, "open the k")["chips"]] == ["Kanban", "Checklist"]
    assert read(intents, "open the kanban")["ready"]["args"] == {"tool": "Kanban"}
    assert read(intents, "open the spaceship")["ready"] is None  # not one of their tools: the AI handles it
    assert read(intents, "turn off the kitchen light")["ready"]["args"]["device"] == "Kitchen Light"
    assert read(intents, "turn off the garage")["ready"] is None


def test_ordinary_messages_are_left_to_the_ai():
    for text in ("hello there", "write me a poem about rain", "what's the weather in Leeds"):
        assert read(make(), text)["ready"] is None


def test_running_works_it_out_again_and_uses_the_ais_own_tool_code():
    intents = make()
    out = asyncio.run(intents.run("check my battery"))
    assert out["ok"] and intents.agent.calls == [("terminal", {"target": "laptop", "command": "battery"})] and "84%" in out["result"]
    assert intents.agent.statuses[-1] == "idle"
    assert not asyncio.run(intents.run("tell me a joke"))["ok"] and len(intents.agent.calls) == 1


def test_what_you_use_moves_up_and_is_kept_on_disk(tmp_path):
    path = tmp_path / "habits.json"
    intents = Intents(Agent(), lambda: ["Kanban", "Notes", "Checklist"], path)
    assert [c["label"] for c in read(intents, "open the")["chips"]][:1] == ["Kanban"]
    for _ in range(3):
        intents.used("open the Checklist", "chip")
    first = read(intents, "open the")["chips"][0]
    assert first["text"] == "open the Checklist" and first.get("yours")
    texts = [c["text"] for c in read(intents, "open the")["chips"]]
    assert len(texts) == len(set(texts)), "the same choice is never shown twice"
    again = Intents(Agent(), lambda: ["Kanban", "Notes", "Checklist"], path)  # after a restart
    assert read(again, "open the")["chips"][0]["text"] == "open the Checklist"


def test_your_usual_reminder_time_comes_first():
    intents = make()
    asyncio.run(intents.run("remind me to stretch at 6:30pm"))
    labels = [c["label"] for c in read(intents, "remind me to drink water")["chips"]]
    assert labels[0] == "at 6:30pm" and "in 20 minutes" in labels


def test_a_message_is_only_suggested_back_after_two_sends():
    intents = make()
    intents.used("summarise my unread emails", "sent")
    assert not [c for c in read(intents, "summ")["chips"] if c.get("yours")]
    intents.used("summarise my unread emails", "sent")
    assert read(intents, "summ")["chips"][0] == {"label": "summarise my unread emails", "text": "summarise my unread emails", "yours": True}


def test_private_looking_things_are_never_kept_and_forget_wipes_it_all():
    intents = make()
    for text in ("my password is hunter2", "the code is 482913", "email jo@example.com the photos", "call 07700900123"):
        intents.used(text, "sent")
        intents.used(text, "sent")
    assert not intents.habits.phrases
    intents.used("check my battery", "chip")
    assert intents.habits.forget() == 1 and not intents.habits.phrases


def test_nothing_runs_while_the_ai_is_busy():
    intents = make()
    intents.agent.busy = True
    assert not asyncio.run(intents.run("check my battery"))["ok"] and not intents.agent.calls
