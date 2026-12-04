"""Provider-neutral types shared by every model adapter.

Internal message format (OpenAI-like, adapters translate to/from their wire format):
    {"role": "system" | "user", "content": str}
    {"role": "assistant", "content": str, "tool_calls": [ToolCall, ...]}   # tool_calls optional
    {"role": "tool", "tool_call_id": str, "name": str, "content": str, "images": [Image, ...]}
    where Image = {"media_type": "image/jpeg", "data": <base64>} (images optional; screenshots)
Tool definitions: {"name": str, "description": str, "parameters": <JSON schema>}
"""
from __future__ import annotations

import contextvars
import json
import math
import os
import re
import time
from collections import deque
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Completion:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    thinking: str = ""  # the model's reasoning, when it shares it (shown to the person who asked)
    finish_reason: str = ""


class ProviderError(Exception):
    """Any failure that should trigger fallback to the next provider in the chain."""


class ReplyLimitReached(Exception):
    """The person's reply tokens ran out mid-reply. `text` is what they had already seen."""

    def __init__(self, text: str) -> None:
        super().__init__("reply limit reached")
        self.text = text


def estimate_tokens(text: str) -> int:
    """The same estimate the control server bills with, so the cut-off and the meter agree."""
    return math.ceil(len(text.encode("utf-8")) / 4) if text else 0


_MAYBE_TOOL_CALL = ("{", "[", "```", "<tool", "<function")
_THINK_OPEN = "<think>"
_SOURCE_FENCE = re.compile(r"^\x60{3}(?:html?|css|javascript|js|jsx|typescript|ts|tsx|python|py|java|kotlin|c|cpp|csharp|go|rust|sql|bash|sh|powershell|mermaid)[ \t]*\r?\n", re.I)


class ReplyStream:
    """Sends a model's reply to the screen as it's written.

    Never shows inline reasoning (<think>…</think>) or a tool call written as text: a reply starting
    like one is held back, and the finished message replaces this live text anyway. Sends are grouped
    so a fast model doesn't flood a phone's connection.
    """

    def __init__(self, send: Callable[[dict], Awaitable[None]], limit: int | None = None, every: float = 0.05) -> None:
        self.send = send
        self.on_context: Callable[[dict], Awaitable[None]] | None = None
        self.on_keep: Callable[[str], Awaitable[None]] | None = None  # keeps a step's words in the chat (agent.py)
        self.limit = limit  # reply tokens this person may still use; None = no limit
        self.every = every
        self.muted = False
        self.reasoning_budget: int | None = None  # short internal calls can limit local reasoning separately
        self.tokens = 0  # written so far this turn, including thinking and tool calls
        self.meter = self  # Code and its checkers share the requesting turn's meter.
        self.output_kind = "reply"
        self.token_bytes: dict[str, int] = {}
        self.last_kind = ""
        self._inline_thinking = False
        self._tag_tail = ""
        self._speed_samples: deque[tuple[float, int]] = deque()
        self._streamed_tokens = 0
        self._raw = ""
        self._sent = 0
        self._last = 0.0

    def _visible(self) -> str:
        text = re.sub(r"<think>.*?</think>\s*", "", self._raw, flags=re.S | re.I)
        if (start := text.lower().find(_THINK_OPEN)) != -1:
            text = text[:start]
        head = text.lstrip()
        if not head:
            return ""
        lowered = head[:10].lower()
        if not _SOURCE_FENCE.match(head) and any(lowered.startswith(mark) or mark.startswith(lowered) for mark in (*_MAYBE_TOOL_CALL, _THINK_OPEN)):
            return ""
        # A tag may be arriving in pieces: hold back a trailing "<thi".
        if (cut := text.rfind("<")) != -1 and _THINK_OPEN.startswith(text[cut:].lower()):
            text = text[:cut]
        return text

    async def feed(self, delta: str) -> None:
        if not delta or self.muted:
            return
        self._raw += delta
        now = time.monotonic()
        # Working out what's visible reads the whole reply so far, so it only happens when it can matter.
        near_limit = self.limit is not None and estimate_tokens(self._raw) > self.limit
        if not near_limit and now - self._last < self.every:
            return
        visible = self._visible()
        over = self.limit is not None and estimate_tokens(visible) > self.limit
        if over:
            visible = visible.encode("utf-8")[:max(0, self.limit) * 4].decode("utf-8", "ignore")
        if len(visible) > self._sent:
            await self.send({"type": "chat_delta", "text": visible[self._sent:]})
            self._sent, self._last = len(visible), now
        if over:
            raise ReplyLimitReached(visible)

    async def reset(self) -> None:
        """A new model call is starting. What the last one said (its words between steps: "Next, I'll write the
        guard…") stays in the chat as a message of its own (on_keep), and the live text starts afresh."""
        if self._tag_tail:
            await count_tokens(self._tag_tail, kind="thinking" if self._inline_thinking else self.output_kind)
        self._tag_tail, self._inline_thinking = "", False
        said = self._visible().strip() if self._raw else ""
        if self._sent:
            await self.send({"type": "chat_delta", "text": "", "reset": True})
        self._raw, self._sent = "", 0
        if said and self.on_keep and not self.muted:
            await self.on_keep(said)

    def output_parts(self, delta: str):
        """Some local endpoints stream reasoning as split <think> tags in ordinary content."""
        data, self._tag_tail = self._tag_tail + delta, ""
        while data:
            mark = "</think>" if self._inline_thinking else "<think>"
            kind = "thinking" if self._inline_thinking else self.output_kind
            pos = data.lower().find(mark)
            if pos >= 0:
                yield kind, data[:pos]
                yield "thinking", data[pos:pos + len(mark)]
                self._inline_thinking = not self._inline_thinking
                data = data[pos + len(mark):]
                continue
            pos = data.rfind("<", max(0, len(data) - len(mark) + 1))
            if pos >= 0 and mark.startswith(data[pos:].lower()):
                data, self._tag_tail = data[:pos], data[pos:]
            yield kind, data
            break

    def record_tokens(self, text: str, kind: str, bulk: bool) -> int:
        before = self.token_bytes.get(kind, 0)
        after = before + len(text.encode("utf-8"))
        self.token_bytes[kind] = after
        count = (after + 3) // 4 - (before + 3) // 4
        self.tokens += count
        self.last_kind = kind
        if not bulk:
            now = time.monotonic()
            self._streamed_tokens += count
            samples = self._speed_samples
            if not samples or now - samples[-1][0] >= 0.1:
                samples.append((now, self._streamed_tokens))
            while samples and now - samples[0][0] > 2:
                samples.popleft()
        return count

    def live_speed(self) -> float:
        samples = self._speed_samples
        if len(samples) < 2 or time.monotonic() - samples[-1][0] > 1:
            return 0
        elapsed = samples[-1][0] - samples[0][0]
        return round((samples[-1][1] - samples[0][1]) / elapsed, 1) if elapsed >= 0.35 else 0


# Set for the length of a person's turn; turns run side by side, so this can't be a shared field.
reply_stream: contextvars.ContextVar[ReplyStream | None] = contextvars.ContextVar("reply_stream", default=None)


# Whose request this is, for a model on someone's device; and a person's own choice of model, when they've made one.
request_actor: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_actor", default=None)
model_override: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar("model_override", default=None)
# Which person's turn in which chat this is ("actor|chat|first-send time"). The same words re-sent right after a turn
# that never answered keep the same identity, so a provider can make a tool action happen at most once per turn.
turn_identity: contextvars.ContextVar[str | None] = contextvars.ContextVar("turn_identity", default=None)
token_counter = None  # the dashboard's odometer
token_listener = None  # told as tokens are written, so people can watch the number climb


async def count_tokens(delta: str, bulk: bool = False, *, kind: str = "tool") -> None:
    """Everything a model writes costs tokens, not only what shows as a reply: thinking and tool calls too.
    bulk: it arrived all at once (a finished paragraph, a reply read back from a file), not as it was written. It
    still adds to the total, but not to the live speed: thousands of tokens landing in one moment aren't a speed."""
    if not delta:
        return
    stream = reply_stream.get()
    meter = stream.meter if stream else None
    count = meter.record_tokens(delta, kind, bulk) if meter else estimate_tokens(delta)
    if token_counter and count:
        if bulk:
            token_counter(count, bulk=True)
        else:
            token_counter(count)
    if stream and stream is not meter:
        stream.tokens += count
    if token_listener:
        await token_listener(meter)


async def stream_text(delta: str, bulk: bool = False) -> None:
    if not delta:
        return
    if stream := reply_stream.get():
        for kind, part in stream.output_parts(delta):
            await count_tokens(part, bulk, kind=kind)
        await stream.feed(delta)
    else:
        await count_tokens(delta, bulk, kind="reply")


class BaseModelProvider(ABC):
    kind = "cloud"  # "local" | "cloud" | "mock"

    def __init__(self, name: str, cfg: dict) -> None:
        self.name = name
        self.cfg = cfg
        self.model = cfg.get("model", "")
        self.timeout = float(cfg.get("timeout", 60))
        self.max_time = self.timeout  # total limit per call (streaming adapters raise this)
        self.vision = bool(cfg.get("vision", False))  # can it read images? (overridden per picked model)
        # Does the server pass `tools` to the model? If not, tools are described in the prompt instead.
        self.native_tools = bool(cfg.get("tool_calling", True))
        env = cfg.get("api_key_env")
        self.api_key = os.environ.get(env, "") if env else cfg.get("api_key", "")

    def available(self) -> tuple[bool, str]:
        env = self.cfg.get("api_key_env")
        if env and not self.api_key:
            return False, f"{env} not set"
        return True, ""

    def support_structured_outputs(self) -> bool:
        """Whether the model can reliably emit native tool calls."""
        return self.native_tools

    @abstractmethod
    async def chat_completion(self, messages: list[dict], tools: list[dict] | None = None,
                              on_progress=None) -> Completion:
        """on_progress(text_so_far, chars) may be awaited while a streaming reply is produced."""

    @abstractmethod
    def stream_chat(self, messages: list[dict]) -> AsyncIterator[str]: ...


NO_VISION_NOTE = "[screenshot omitted: the selected model can't see images — pick a vision model]"


def parse_arguments(raw: Any) -> dict[str, Any]:
    """Tool-call arguments arrive as a JSON string (OpenAI) or object (Ollama, Anthropic)."""
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError as e:
        raise ProviderError(f"tool arguments are not valid JSON: {e}") from e
    if not isinstance(value, dict):
        raise ProviderError("tool arguments must be a JSON object")
    return value
