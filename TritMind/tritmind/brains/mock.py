"""A fake brain for tests and offline demos.

``ScriptedBrain`` answers from three sources, checked in order:

1. ``rules`` - ``(pattern, reply)`` pairs. If the regex ``pattern`` matches the
   prompt (system + every message, joined), that reply is used. Rules make tests
   robust when many components call the brain in an unpredictable order.
2. the ``replies`` queue - played back first-in, first-out.
3. ``default`` - used when nothing else applies.

A reply can be a ``str`` (tool calls and ``<think>`` blocks inside it are parsed
like real model output), a ``BrainReply``, or a callable
``fn(messages, tools) -> str | BrainReply``.
"""
from __future__ import annotations

import re
import threading
from collections import deque
from typing import Any, Callable

from ..textutil import strip_thinking
from .base import Brain, BrainReply, Message, ToolSpec
from .toolparse import parse_tool_calls

Reply = Any  # str | BrainReply | Callable[[list[Message], list[ToolSpec] | None], str | BrainReply]


class ScriptedBrain(Brain):
    name = "scripted"
    supports_vision = True
    supports_native_tools = True
    supports_thinking = True
    supports_parallel = True

    def __init__(self, replies: list[Reply] | None = None, default: Reply = "OK", rules: list[tuple[str, Reply]] | None = None):
        self.queue: deque = deque(replies or [])
        self.default = default
        self.rules = [(re.compile(p, re.S | re.I), r) for p, r in (rules or [])]
        self.calls: list[dict] = []
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- scripting
    def push(self, *replies: Reply) -> "ScriptedBrain":
        with self._lock:
            self.queue.extend(replies)
        return self

    def add_rule(self, pattern: str, reply: Reply) -> "ScriptedBrain":
        with self._lock:
            self.rules.append((re.compile(pattern, re.S | re.I), reply))
        return self

    @staticmethod
    def prompt_text(messages: list[Message]) -> str:
        return "\n".join(f"[{m.role}] {m.content}" for m in messages)

    def last_prompt(self) -> str:
        return self.prompt_text(self.calls[-1]["messages"]) if self.calls else ""

    # ---------------------------------------------------------------- Brain API
    def chat(self, messages, tools=None, *, temperature=None, max_tokens=None, thinking=False, effort=None, on_token=None) -> BrainReply:
        prompt = self.prompt_text(messages)
        with self._lock:
            self.calls.append(
                {"messages": list(messages), "tools": list(tools or []), "temperature": temperature, "max_tokens": max_tokens, "thinking": thinking, "effort": effort}
            )
            reply: Reply = None
            for pattern, rule_reply in self.rules:
                if pattern.search(prompt):
                    reply = rule_reply
                    break
            if reply is None:
                reply = self.queue.popleft() if self.queue else self.default
        if callable(reply) and not isinstance(reply, BrainReply):
            reply = reply(messages, tools)
        if isinstance(reply, BrainReply):
            out = reply
        else:
            text, calls = parse_tool_calls(str(reply), tools)
            visible, thought = strip_thinking(text)
            out = BrainReply(text=visible, thinking=thought, tool_calls=calls, stop_reason="tool_use" if calls else "end")
        if on_token and out.text:
            on_token(out.text)
        return out
