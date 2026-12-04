"""Make a request fit the model's memory (its context window) before it is sent.

A local llama.cpp model refuses a prompt that is even one token too long ("exceeds the available context size").
Chat history is already capped, but a long coding task piles tool results into a single turn, so this trims what the
model reads for this one request only. The chat itself, and everything the person sees, is left alone.

Order of trimming, gentlest first:
1. older tool results shrink to a short head (the newest results stay whole),
2. the oldest whole turns are left out (always at a user message, so a tool call never loses its result),
3. anything still too big is cut in the middle, biggest first (the system prompt and the newest message last).
"""
from __future__ import annotations

import json
import re

TRIMMED_RESULT = "\n…[older tool result shortened so the conversation fits the model's memory]"
CUT_MIDDLE = "\n…[{n} characters left out here so the conversation fits the model's memory]…\n"
LEFT_OUT = ("\n\n(Earlier parts of this conversation were left out so it fits this model's memory. "
            "If you need something from them, check your work notes or ask.)")
KEEP_WHOLE_RESULTS = 2  # the newest tool results are what the model is working from
RESULT_HEAD = 400
PER_MESSAGE = 8  # chat-template tokens around each message
OVERFLOW = re.compile(r"exceed_context_size_error|exceeds the available context size|context length|context window|"
                      r"maximum context|too many tokens", re.I)


def tokens(text: str) -> int:
    """Deliberately generous: code and JSON run about 3 bytes a token, more than the usual 4 for prose."""
    return (len(text.encode("utf-8")) + 2) // 3 if text else 0


def message_tokens(m: dict) -> int:
    content = m.get("content")
    n = PER_MESSAGE + tokens(content if isinstance(content, str) else "")
    for call in m.get("tool_calls") or []:
        n += tokens(getattr(call, "name", "") or "") + tokens(json.dumps(getattr(call, "arguments", {}), ensure_ascii=False))
    n += 800 * len(m.get("images") or [])
    return n


def tools_tokens(tools: list[dict] | None) -> int:
    return sum(tokens(json.dumps(t, ensure_ascii=False)) for t in tools or [])


def total(messages: list[dict]) -> int:
    return sum(message_tokens(m) for m in messages)


def overflow_numbers(error: str) -> tuple[int, int] | None:
    """(prompt tokens, context size) from llama.cpp's refusal, when it says them."""
    if not OVERFLOW.search(error or ""):
        return None
    prompt = re.search(r'n_prompt_tokens"?\s*:\s*(\d+)', error) or re.search(r"request \((\d+) tokens\)", error)
    ctx = re.search(r'n_ctx"?\s*:\s*(\d+)', error) or re.search(r"context size \((\d+) tokens\)", error)
    return (int(prompt[1]) if prompt else 0, int(ctx[1]) if ctx else 0)


def _cut_middle(text: str, keep_chars: int) -> str:
    if len(text) <= keep_chars:
        return text
    keep_chars = max(200, keep_chars)
    head = keep_chars * 2 // 3
    tail = keep_chars - head
    return text[:head] + CUT_MIDDLE.format(n=len(text) - keep_chars) + text[-tail:]


def fit(messages: list[dict], budget: int) -> tuple[list[dict], bool]:
    """messages trimmed to about `budget` tokens; the bool says whether anything was trimmed."""
    if budget <= 0 or total(messages) <= budget:
        return messages, False
    out = [dict(m) for m in messages]
    first = next((i for i, m in enumerate(out) if m.get("role") != "system"), len(out))

    # 1. older tool results shrink
    results = [i for i, m in enumerate(out) if m.get("role") == "tool"]
    for i in results[:-KEEP_WHOLE_RESULTS] if len(results) > KEEP_WHOLE_RESULTS else []:
        if total(out) <= budget:
            return out, True
        content = out[i].get("content") or ""
        if len(content) > RESULT_HEAD + len(TRIMMED_RESULT):
            out[i]["content"] = content[:RESULT_HEAD] + TRIMMED_RESULT
        out[i].pop("images", None)
    if total(out) <= budget:
        return out, True

    # 2. the oldest turns are left out, cutting only where a user message starts
    users = [i for i in range(first + 1, len(out)) if out[i].get("role") == "user"]
    dropped = False
    for cut in users:
        if total(out[:first] + out[cut:]) <= budget or cut == users[-1]:
            out = out[:first] + out[cut:]
            dropped = True
            break
    if dropped:
        if first and isinstance(out[first - 1].get("content"), str):
            out[first - 1]["content"] += LEFT_OUT
        elif out and isinstance(out[first].get("content"), str):
            out[first]["content"] = LEFT_OUT.strip() + "\n\n" + out[first]["content"]
    if total(out) <= budget:
        return out, True

    # 3. still too big (one huge turn): cut the biggest texts in the middle, the newest message and system prompt last
    last = len(out) - 1
    for _ in range(len(out) * 2):
        over = total(out) - budget
        if over <= 0:
            break
        order = sorted((i for i, m in enumerate(out) if isinstance(m.get("content"), str) and len(m["content"]) > 600),
                       key=lambda i: (i == last or out[i].get("role") == "system", -len(out[i]["content"])))
        if not order:
            break
        i = order[0]
        text = out[i]["content"]
        out[i]["content"] = _cut_middle(text, len(text) - over * 3 - 200)
        if out[i]["content"] == text:
            break
    return out, True
