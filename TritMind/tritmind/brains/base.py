"""The contract every "brain" (language model backend) follows.

TritMind's mind - emotions, memory, learning, the council, deep thinking - is
written once against this interface. A brain only has to turn a list of
``Message`` objects (plus optional tool definitions) into a ``BrainReply``.

Backends:
    * ``HuggingFaceBrain``  - runs an open model on your own GPU (Colab)   [hf_local.py]
    * ``OpenAICompatBrain`` - any OpenAI-style server: Ollama, LM Studio, vLLM [openai_compat.py]
    * ``ClaudeBrain``       - Anthropic's Claude API                        [anthropic_api.py]
    * ``ScriptedBrain``     - a fake for tests and offline demos            [mock.py]
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable

from ..textutil import extract_json, short_id

ROLES = ("system", "user", "assistant", "tool")


@dataclass
class ToolCall:
    """A request from the model to run one tool."""

    name: str
    arguments: dict = field(default_factory=dict)
    id: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            self.id = "call_" + short_id()
        if self.arguments is None:
            self.arguments = {}

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}

    @classmethod
    def from_dict(cls, d: dict) -> "ToolCall":
        return cls(name=d["name"], arguments=d.get("arguments") or {}, id=d.get("id", ""))


@dataclass
class ToolSpec:
    """A tool the model may call. ``parameters`` is a JSON Schema object."""

    name: str
    description: str
    parameters: dict = field(default_factory=lambda: {"type": "object", "properties": {}, "required": []})

    def to_openai(self) -> dict:
        """OpenAI / Hugging Face chat-template shape."""
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}

    def to_anthropic(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.parameters}


@dataclass
class Message:
    """One turn of a conversation, independent of any particular model API.

    * ``images`` may hold paths, URLs, ``data:`` URIs or ``PIL.Image`` objects.
    * ``tool_calls`` is set on assistant messages that asked for tools.
    * ``tool_call_id`` / ``name`` are set on ``role="tool"`` results.
    * ``thinking`` keeps an assistant's reasoning (shown to the user, not replayed to local models).
    * ``provider_data`` holds a backend's raw payload so it can be replayed verbatim
      (e.g. Claude content blocks, which must be sent back unchanged).
    """

    role: str
    content: str = ""
    images: list = field(default_factory=list)
    tool_calls: list = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    thinking: str = ""
    provider_data: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}, got {self.role!r}")
        if self.content is None:
            self.content = ""
        self.images = list(self.images or [])
        self.tool_calls = list(self.tool_calls or [])

    # -- constructors
    @classmethod
    def system(cls, text: str) -> "Message":
        return cls("system", text)

    @classmethod
    def user(cls, text: str, images: list | None = None) -> "Message":
        return cls("user", text, images=list(images or []))

    @classmethod
    def assistant(cls, text: str = "", tool_calls: list | None = None, thinking: str = "") -> "Message":
        return cls("assistant", text, tool_calls=list(tool_calls or []), thinking=thinking)

    @classmethod
    def tool(cls, content: str, tool_call_id: str | None = None, name: str | None = None) -> "Message":
        return cls("tool", content, tool_call_id=tool_call_id, name=name)

    # -- serialisation (images that are not plain strings are dropped)
    def to_dict(self) -> dict:
        return {
            "role": self.role,
            "content": self.content,
            "images": [i for i in self.images if isinstance(i, str)],
            "tool_calls": [c.to_dict() for c in self.tool_calls],
            "tool_call_id": self.tool_call_id,
            "name": self.name,
            "thinking": self.thinking,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Message":
        return cls(
            role=d["role"],
            content=d.get("content", ""),
            images=d.get("images") or [],
            tool_calls=[ToolCall.from_dict(c) for c in d.get("tool_calls") or []],
            tool_call_id=d.get("tool_call_id"),
            name=d.get("name"),
            thinking=d.get("thinking", ""),
        )


@dataclass
class BrainReply:
    """What a brain returns. ``stop_reason`` is one of: end, tool_use, max_tokens, refusal, error."""

    text: str = ""
    thinking: str = ""
    tool_calls: list = field(default_factory=list)
    stop_reason: str = "end"
    usage: dict = field(default_factory=dict)
    raw: Any = None
    provider_data: dict = field(default_factory=dict)

    def to_message(self) -> Message:
        return Message(
            "assistant", self.text, tool_calls=list(self.tool_calls), thinking=self.thinking, provider_data=dict(self.provider_data)
        )


class BrainError(RuntimeError):
    """A backend failed in a way the caller should hear about (bad config, model missing, API error)."""


class Brain(ABC):
    """Base class for language-model backends."""

    name: str = "brain"
    supports_vision: bool = False  # can it look at images?
    supports_native_tools: bool = False  # does it have real tool calling (vs. our text protocol)?
    supports_thinking: bool = False  # does it have a reasoning mode?
    supports_parallel: bool = False  # safe to call from several threads at once (remote APIs)?
    context_chars: int = 48_000  # rough prompt budget (characters) callers should stay under

    @abstractmethod
    def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        thinking: bool = False,
        effort: str | None = None,
        on_token: Callable[[str], None] | None = None,
    ) -> BrainReply:
        """Generate the next assistant turn.

        ``thinking`` asks for the model's reasoning mode (if it has one). ``effort``
        is a hint ("low" | "medium" | "high" | "xhigh" | "max") for backends that
        support it. ``on_token`` receives text chunks as they stream (if supported).
        """

    # ---------------------------------------------------------------- helpers
    def complete(self, prompt: str, system: str = "", images: list | None = None, **kwargs: Any) -> str:
        """One-shot convenience: a single user prompt in, answer text out."""
        msgs = ([Message.system(system)] if system else []) + [Message.user(prompt, images=images)]
        return self.chat(msgs, **kwargs).text

    def ask_json(self, prompt: str, system: str = "", default: Any = None, retries: int = 1, **kwargs: Any) -> Any:
        """Ask for a JSON answer and parse it forgivingly; re-asks ``retries`` times on failure."""
        msgs = ([Message.system(system)] if system else []) + [Message.user(prompt)]
        for attempt in range(retries + 1):
            reply = self.chat(msgs, **kwargs)
            value = extract_json(reply.text, default=None)
            if value is not None:
                return value
            if attempt < retries:
                msgs = msgs + [
                    reply.to_message(),
                    Message.user("That was not valid JSON. Reply again with ONLY the JSON value - no prose, no code fences."),
                ]
        return default

    def describe(self) -> str:
        caps = [c for c, ok in (("vision", self.supports_vision), ("tools", self.supports_native_tools), ("thinking", self.supports_thinking)) if ok]
        return f"{self.name} ({', '.join(caps) or 'text only'})"

    def close(self) -> None:
        """Release resources (GPU memory, HTTP sessions). Safe to call twice."""
