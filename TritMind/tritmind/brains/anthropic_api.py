"""A brain backed by Claude, through the official ``anthropic`` Python SDK.

    ClaudeBrain()                                  # claude-opus-5-5, key from ANTHROPIC_API_KEY or `ant auth login`
    ClaudeBrain(model="claude-sonnet-5-5", effort="medium")

What it does on every request:

* **streams** the reply (``client.beta.messages.stream`` + ``get_final_message``), so long
  answers never hit HTTP timeouts and tokens can be shown live;
* uses **adaptive thinking** (``thinking={"type": "adaptive", "display": "summarized"}``) and
  controls depth with ``output_config={"effort": ...}`` - sampling knobs like temperature
  are not sent (current Claude models reject them);
* turns on **server-side refusal fallbacks** (``fallbacks="default"`` with the
  ``server-side-fallback-2026-07-01`` beta): if a request is declined by a safety
  classifier, the API retries it on a fallback model in the same call. If your SDK or
  account doesn't support that, TritMind quietly retries without it and remembers;
* passes Claude's own content blocks (including thinking blocks) back **unchanged** on
  later turns, as the API requires.

Costs money per token - see https://www.anthropic.com/pricing.
"""
from __future__ import annotations

import sys
import time
from typing import Any, Callable

from ..log import LogFn, ensure_log
from ..textutil import truncate
from ..vision import image_to_base64
from .base import Brain, BrainError, BrainReply, Message, ToolCall, ToolSpec

FALLBACK_BETA = "server-side-fallback-2026-07-01"
STOP_REASONS = {"end_turn": "end", "pause_turn": "end", "stop_sequence": "end", "tool_use": "tool_use", "max_tokens": "max_tokens", "refusal": "refusal"}


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _block_dict(block: Any) -> dict:
    for attr in ("to_dict", "model_dump"):
        fn = getattr(block, attr, None)
        if callable(fn):
            try:
                d = fn() if attr == "to_dict" else fn(exclude_none=True)
                if isinstance(d, dict):
                    return d
            except Exception:
                pass
    if isinstance(block, dict):
        return dict(block)
    keys = ("type", "text", "thinking", "signature", "id", "name", "input", "data")
    return {k: getattr(block, k) for k in keys if getattr(block, k, None) is not None}


class ClaudeBrain(Brain):
    supports_vision = True
    supports_native_tools = True
    supports_thinking = True
    supports_parallel = True
    context_chars = 600_000

    def __init__(
        self,
        model: str = "claude-opus-5-5",
        api_key: str | None = None,
        effort: str = "high",
        max_tokens: int = 64000,
        use_fallbacks: bool = True,
        client: Any = None,
        log: LogFn | None = None,
    ):
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.use_fallbacks = use_fallbacks
        self.log = ensure_log(log)
        self.name = model
        self._api_key = api_key
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise BrainError("The Claude brain needs the Anthropic SDK: pip install anthropic") from exc
            self._client = anthropic.Anthropic(api_key=self._api_key) if self._api_key else anthropic.Anthropic()
        return self._client

    # ---------------------------------------------------------------- conversion
    def _user_blocks(self, m: Message) -> list[dict]:
        blocks: list[dict] = []
        for img in m.images:
            try:
                media, data = image_to_base64(img)
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
            except Exception as exc:
                blocks.append({"type": "text", "text": f"(an image could not be loaded: {exc})"})
        blocks.append({"type": "text", "text": m.content or "(empty message)"})
        return blocks

    def convert(self, messages: list[Message]) -> tuple[str, list[dict]]:
        """``(system, messages)`` in Claude's format. Tool results become one user message of tool_result blocks."""
        system_parts: list[str] = []
        out: list[dict] = []
        pending: list[dict] = []

        def flush() -> None:
            if pending:
                out.append({"role": "user", "content": list(pending)})
                pending.clear()

        for m in messages:
            if m.role == "system":
                if m.content.strip():
                    system_parts.append(m.content.strip())
                continue
            if m.role == "tool":
                content = m.content if (m.content or "").strip() else "(no output)"
                block = {"type": "tool_result", "tool_use_id": m.tool_call_id or "", "content": content}
                if content.lstrip().startswith(("Error", "Not run")):
                    block["is_error"] = True
                pending.append(block)
                continue
            flush()
            if m.role == "user":
                out.append({"role": "user", "content": self._user_blocks(m)})
            else:  # assistant
                raw = (m.provider_data or {}).get("anthropic_content")
                if raw:
                    out.append({"role": "assistant", "content": raw})  # replayed verbatim (thinking blocks included)
                    continue
                blocks: list[dict] = []
                if m.content:
                    blocks.append({"type": "text", "text": m.content})
                for c in m.tool_calls:
                    blocks.append({"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments or {}})
                out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no reply)"}]})
        flush()
        if not out or out[0]["role"] != "user":
            out.insert(0, {"role": "user", "content": [{"type": "text", "text": "(start of conversation)"}]})
        return "\n\n".join(system_parts), out

    # ---------------------------------------------------------------- calling the API
    def _drain(self, stream: Any, on_token: Callable[[str], None] | None) -> Any:
        for event in stream:
            if on_token is None:
                continue
            if _get(event, "type") == "content_block_delta":
                delta = _get(event, "delta")
                if _get(delta, "type") == "text_delta":
                    text = _get(delta, "text", "")
                    if text:
                        on_token(text)
        return stream.get_final_message()

    def _wrap(self, exc: Exception) -> BrainError:
        anthropic = sys.modules.get("anthropic")
        name = type(exc).__name__
        status = getattr(exc, "status_code", None)
        message = getattr(exc, "message", None) or str(exc)
        if anthropic is not None:
            if isinstance(exc, getattr(anthropic, "AuthenticationError", ())):
                return BrainError("Claude rejected the credentials. Set ANTHROPIC_API_KEY (or run `ant auth login`).")
            if isinstance(exc, getattr(anthropic, "PermissionDeniedError", ())):
                return BrainError(f"This API key can't use {self.model}: {message}")
            if isinstance(exc, getattr(anthropic, "NotFoundError", ())):
                return BrainError(f"Model {self.model!r} was not found: {message}")
            if isinstance(exc, getattr(anthropic, "RateLimitError", ())):
                return BrainError(f"Claude is rate-limiting you - wait a bit and try again. ({message})")
            if isinstance(exc, getattr(anthropic, "APIStatusError", ())):
                return BrainError(f"Claude API error {status}: {message}")
            if isinstance(exc, getattr(anthropic, "APIConnectionError", ())):
                return BrainError(f"Can't reach the Claude API (network problem): {message}")
        return BrainError(f"Claude request failed ({name}{f' {status}' if status else ''}): {message}")

    @staticmethod
    def _fallback_unsupported(exc: Exception) -> bool:
        text = str(exc).lower()
        if isinstance(exc, TypeError):
            return "unexpected keyword" in text or "fallbacks" in text or "betas" in text
        status = getattr(exc, "status_code", None)
        return status == 400 and any(w in text for w in ("fallback", "beta"))

    def _send(self, params: dict, on_token: Callable[[str], None] | None) -> Any:
        if self.use_fallbacks:
            try:
                with self.client.beta.messages.stream(**params, betas=[FALLBACK_BETA], fallbacks="default") as stream:
                    return self._drain(stream, on_token)
            except BrainError:
                raise
            except Exception as exc:
                if not self._fallback_unsupported(exc):
                    raise self._wrap(exc) from exc
                self.use_fallbacks = False
                self.log(self.name, "refusal fallbacks aren't available here - continuing without them", "warn")
        try:
            with self.client.messages.stream(**params) as stream:
                return self._drain(stream, on_token)
        except BrainError:
            raise
        except Exception as exc:
            raise self._wrap(exc) from exc

    def chat(self, messages, tools=None, *, temperature=None, max_tokens=None, thinking=False, effort=None, on_token=None) -> BrainReply:
        # temperature is accepted for interface compatibility but never sent: current Claude models reject it.
        system, msgs = self.convert(list(messages))
        params: dict = {
            "model": self.model,
            "max_tokens": int(max_tokens or self.max_tokens),
            "messages": msgs,
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": effort or ("xhigh" if thinking else self.effort)},
        }
        if system:
            params["system"] = system
        if tools:
            params["tools"] = [{**t.to_anthropic(), "eager_input_streaming": True} for t in tools]
        started = time.time()
        message = self._send(params, on_token)
        return self._parse(message, started)

    def _parse(self, message: Any, started: float) -> BrainReply:
        texts, thoughts, calls = [], [], []
        for block in _get(message, "content", []) or []:
            kind = _get(block, "type")
            if kind == "text":
                texts.append(_get(block, "text", ""))
            elif kind == "thinking":
                thoughts.append(_get(block, "thinking", "") or "")
            elif kind == "tool_use":
                args = _get(block, "input", {}) or {}
                calls.append(ToolCall(id=_get(block, "id", ""), name=_get(block, "name", ""), arguments=dict(args) if isinstance(args, dict) else {"input": args}))
        stop = STOP_REASONS.get(_get(message, "stop_reason"), "end")
        text = "".join(texts).strip()
        if stop == "max_tokens" and calls:
            self.log(self.name, "the reply was cut off mid tool call - not running the truncated call", "warn")
            calls = []
        if stop == "refusal":
            details = _get(message, "stop_details")
            category = _get(details, "category") if details is not None else None
            text = (text + f"\n\n(Claude declined this request{': ' + str(category) if category else ''}.)").strip()
        if calls and stop != "refusal":
            stop = "tool_use"
        try:
            content = message.to_dict()["content"]
        except Exception:
            content = [_block_dict(b) for b in _get(message, "content", []) or []]
        usage_obj = _get(message, "usage")
        usage = {
            "input_tokens": _get(usage_obj, "input_tokens", 0) if usage_obj is not None else 0,
            "output_tokens": _get(usage_obj, "output_tokens", 0) if usage_obj is not None else 0,
            "seconds": round(time.time() - started, 2),
        }
        return BrainReply(
            text=text,
            thinking="\n\n".join(t for t in thoughts if t).strip(),
            tool_calls=calls,
            stop_reason=stop,
            usage=usage,
            raw=message,
            provider_data={"anthropic_content": content},
        )

    def describe(self) -> str:
        return f"Claude ({self.model}, effort {self.effort}; vision, tools, adaptive thinking)"

    def __repr__(self) -> str:
        return f"<ClaudeBrain {self.model} {truncate(str(self.effort), 10, 0)}>"
