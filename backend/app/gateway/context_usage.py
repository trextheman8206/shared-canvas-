"""Small, text-free context summaries for the model request in the open chat."""
from __future__ import annotations

import json
from contextvars import ContextVar
import time

from .base import estimate_tokens, reply_stream


def context_breakdown(messages: list[dict], tools: list[dict] | None, *, vision: bool) -> tuple[dict, int]:
    counts = dict(messages=0, system=0, results=0, tools=0, mcp=0)
    images = 0
    for msg in messages:
        key = {"system": "system", "tool": "results"}.get(msg["role"], "messages")
        counts[key] += estimate_tokens(msg.get("content") or "")
        for call in msg.get("tool_calls") or []:
            counts[key] += estimate_tokens(call.name) + estimate_tokens(json.dumps(call.arguments, ensure_ascii=False))
        if vision:
            images += len(msg.get("images") or [])
    for tool in tools or []:
        key = "mcp" if tool["name"].startswith("mcp__") else "tools"
        counts[key] += estimate_tokens(json.dumps(tool, ensure_ascii=False))
    return counts, images


def token_count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


tool_history_trim: ContextVar[tuple[int, int]] = ContextVar("tool_history_trim", default=(0, 0))


model_listener = None  # set by main: told which model a request is going to (the token speed log keeps it)


async def begin_context(messages, tools, model, limit, vision):
    if model_listener:
        model_listener((model or "").split("::", 1)[-1] or None)
    stream = reply_stream.get()
    if not stream or not stream.on_context:
        return None
    counts, images = context_breakdown(messages, tools, vision=vision)
    stream.last_request = (messages, tools)  # kept in memory only, for Context's details
    snapshot = {"model": (model or "").split("::", 1)[-1], "limit": token_count(limit) or None, "at": time.time(),
                "counts": counts, "images": images, "input": None, "generated": None}
    saved, shortened = tool_history_trim.get()
    if saved > 0:
        snapshot.update(tool_history_tokens_saved=saved, tool_history_outputs_shortened=shortened)
    await stream.on_context(snapshot)
    return snapshot


async def finish_context(snapshot, input_tokens, generated_tokens) -> None:
    if snapshot is None or (input_tokens is None and generated_tokens is None):
        return
    stream = reply_stream.get()
    await stream.on_context({**snapshot, "input": token_count(input_tokens), "generated": token_count(generated_tokens)})
