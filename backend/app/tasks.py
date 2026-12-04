"""What each chat is working towards: its live plan, its goal, and each person's own slash commands.

A plan belongs to one chat of one person. Its wording is fixed once approved. Unfinished approved
plans survive a restart and can be explicitly resumed.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

from .chats import owner_key

MAX_STEPS = 40
MAX_COMMANDS = 50
COMMAND_NAME = re.compile(r"[a-z][a-z0-9]{0,23}")
CONTINUE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|yes|yeah|yep|sure|please|pls|now|then|so|and)\W+)*"
    r"(?:continue|keep going|keep working|keep at it|carry on|go on|go ahead|resume|proceed|finish|do the rest|start|begin|run the plan|do the plan|"
    r"pick (?:it|this|that)? ?(?:back )?up|next(?: step)?|more)"
    r"(?:\W+(?:it|this|that|please|now|up|on|working|the (?:task|work|rest|job|plan|steps?|app|game|code)|"
    r"(?:from )?where (?:you|we|it) (?:left off|stopped|were)|what you (?:were doing|started)|from there|building|adding))*\W*$", re.I)


def is_continue(text: str) -> bool:
    """"continue", "keep going please", "continue from where you left off"…: the same job, not a new one."""
    return len(text) <= 80 and bool(CONTINUE.match(text.strip()))


def is_plan_continue(text: str) -> bool:
    return bool(re.fullmatch(r"(?:please\s+)?(?:continue|resume)(?:\s+(?:the\s+)?plan)?[.!]?", text.strip(), re.I))


def earlier_request(history: list[dict]) -> str:
    """The last real request in this chat, before this message and any other "continue"s."""
    answers = []
    for message in reversed(history[:-1]):
        if message.get("role") != "user" or message.get("hidden"):
            continue
        text = str(message.get("display") or message.get("content") or "").strip()
        if question := message.get("clarification"):
            answers.append(f"Question: {question}\nUser's answer: {text}")
            continue
        if text and not text.startswith("/") and not is_continue(text):
            return "\n\n".join([text, *reversed(answers)])
    return ""


class Tasks:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.data: dict = {"plans": {}, "goals": {}, "commands": {}}
        try:
            self.data.update(json.loads(path.read_text("utf-8")))
        except (OSError, json.JSONDecodeError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), "utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _key(actor: str | None, chat_id: str | None) -> str:
        return f"{owner_key(actor)}/{chat_id}"

    # -- plans ---------------------------------------------------------------------------------
    def plan(self, actor: str | None, chat_id: str | None) -> dict | None:
        return self.data["plans"].get(self._key(actor, chat_id))

    def plans_of(self, actor: str | None) -> dict[str, dict]:
        """chat id → plan, for showing each chat's plan when it's opened."""
        prefix = owner_key(actor) + "/"
        return {key[len(prefix):]: plan for key, plan in self.data["plans"].items() if key.startswith(prefix)}

    def start_plan(self, actor: str | None, chat_id: str | None, request: str, steps: list[str], *, thinking: str | None = None, approved: bool = False) -> dict:
        cleaned = [{"text": str(s).strip()[:300], "status": "todo"} for s in steps if str(s).strip()][:MAX_STEPS]
        plan = {"id": uuid.uuid4().hex[:10], "chat_id": chat_id, "request": request[:1500], "steps": cleaned,
                "status": "working", "updated": time.time()}
        if thinking:
            plan["thinking"] = thinking
        if approved:
            plan["approved"] = True
        with self._lock:
            self.data["plans"][self._key(actor, chat_id)] = plan
            self._save()
        return plan

    def _change(self, plan: dict) -> dict:
        plan["updated"] = time.time()
        if plan["steps"] and all(s["status"] == "done" for s in plan["steps"]):
            plan["status"] = "done"
        elif plan["status"] == "done":
            plan["status"] = "paused"  # someone added a step to a finished plan: there's more to do
        with self._lock:
            self._save()
        return plan

    def add_step(self, actor: str | None, chat_id: str | None, text: str) -> dict:
        """Starts a plan if the chat has none, so anyone can write their own."""
        text = str(text).strip()[:300]
        if not text:
            raise ValueError("A step needs some words.")
        plan = self.plan(actor, chat_id)
        if not plan:
            plan = self.start_plan(actor, chat_id, "", [text])
            plan["status"] = "paused"
            return self._change(plan)
        self._editable(plan)
        if len(plan["steps"]) >= MAX_STEPS:
            raise ValueError(f"A plan can have {MAX_STEPS} steps.")
        plan["steps"].append({"text": text, "status": "todo"})
        return self._change(plan)

    def _step(self, plan: dict | None, index: int) -> dict:
        if not plan or not 0 <= index < len(plan["steps"]):
            raise ValueError(f"There's no step {index + 1}.")
        return plan["steps"][index]

    @staticmethod
    def _editable(plan: dict | None) -> None:
        if plan and plan.get("approved"):
            raise ValueError("The approved plan is locked. Review a new plan to change its steps.")

    def remove_step(self, actor: str | None, chat_id: str | None, index: int) -> dict | None:
        plan = self.plan(actor, chat_id)
        self._editable(plan)
        step = self._step(plan, index)
        plan["steps"].remove(step)
        if not plan["steps"]:
            self.delete_plan(actor, chat_id)
            return None
        return self._change(plan)

    def edit_step(self, actor: str | None, chat_id: str | None, index: int, text: str) -> dict:
        text = str(text).strip()[:300]
        if not text:
            raise ValueError("A step needs some words.")
        plan = self.plan(actor, chat_id)
        self._editable(plan)
        step = self._step(plan, index)
        step["text"] = text
        return self._change(plan)

    def set_status(self, plan: dict, index: int, status: str) -> dict:
        self._step(plan, index)["status"] = status
        return self._change(plan)

    def mark_plan(self, plan: dict, status: str) -> dict:
        plan["status"] = status
        return self._change(plan)

    def delete_plan(self, actor: str | None, chat_id: str | None) -> bool:
        with self._lock:
            found = self.data["plans"].pop(self._key(actor, chat_id), None)
            self._save()
        return found is not None

    @staticmethod
    def next_step(plan: dict | None) -> tuple[int, dict] | None:
        for i, step in enumerate((plan or {}).get("steps") or []):
            if step["status"] != "done":
                return i, step
        return None

    # -- goals ---------------------------------------------------------------------------------
    def goal(self, actor: str | None, chat_id: str | None) -> str:
        return self.data["goals"].get(self._key(actor, chat_id), "")

    def set_goal(self, actor: str | None, chat_id: str | None, text: str) -> None:
        with self._lock:
            if text:
                self.data["goals"][self._key(actor, chat_id)] = text[:1000]
            else:
                self.data["goals"].pop(self._key(actor, chat_id), None)
            self._save()

    # -- a person's own slash commands ---------------------------------------------------------
    def commands_of(self, actor: str | None) -> dict[str, dict]:
        return self.data["commands"].get(owner_key(actor), {})

    def save_command(self, actor: str | None, name: str, prompt: str, about: str = "", reserved: set[str] | None = None) -> dict:
        name = str(name).strip().lstrip("/").lower()
        if not COMMAND_NAME.fullmatch(name):
            raise ValueError("A command's name is one word of letters and numbers, like: summary")
        if reserved and name in reserved:
            raise ValueError(f"/{name} is already a built-in command. Pick another name.")
        prompt = str(prompt).strip()[:4000]
        if not prompt:
            raise ValueError("Say what the command should do.")
        owner = owner_key(actor)
        with self._lock:
            mine = self.data["commands"].setdefault(owner, {})
            if name not in mine and len(mine) >= MAX_COMMANDS:
                raise ValueError(f"You can have {MAX_COMMANDS} of your own commands.")
            mine[name] = {"name": name, "prompt": prompt, "about": str(about).strip()[:120] or prompt[:80], "custom": True,
                          "hint": "[anything]" if "$ARGS" in prompt else ""}
            self._save()
        return mine[name]

    def remove_command(self, actor: str | None, name: str) -> bool:
        with self._lock:
            found = self.data["commands"].get(owner_key(actor), {}).pop(str(name).strip().lstrip("/").lower(), None)
            self._save()
        return found is not None


def fill_command(prompt: str, rest: str) -> str:
    """$ARGS is whatever was typed after the command. Without it, those words just go on the end."""
    if "$ARGS" in prompt:
        return prompt.replace("$ARGS", rest)
    return f"{prompt}\n\n{rest}" if rest else prompt
