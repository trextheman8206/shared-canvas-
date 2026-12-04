"""Adapter for the Anthropic Messages API (native wire format, no SDK dependency)."""
from __future__ import annotations

import json
import re
from typing import AsyncIterator

import httpx

from ..usage import BudgetExceeded, estimate_input_tokens
from .base import BaseModelProvider, Completion, ProviderError, ToolCall, count_tokens, parse_arguments, stream_text
from .context_usage import begin_context, finish_context

API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MAX_TOKENS = 16000


class AnthropicProvider(BaseModelProvider):
    kind = "cloud"
    budget = None  # usage.Budget: the spending limits from Settings

    def __init__(self, name: str, cfg: dict) -> None:
        super().__init__(name, cfg)
        self.max_time = float(cfg.get("max_time", 900))  # replies stream, so `timeout` is the idle limit

    def _headers(self) -> dict:
        return {"x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}

    @staticmethod
    def _convert(messages: list[dict]) -> tuple[str, list[dict]]:
        system_parts: list[str] = []
        out: list[dict] = []

        def push(role: str, blocks: list[dict]) -> None:
            # Anthropic requires strictly alternating roles; merge consecutive same-role turns.
            if out and out[-1]["role"] == role:
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": blocks})

        for m in messages:
            role = m["role"]
            if role == "system":
                system_parts.append(m["content"])
            elif role == "user":
                push("user", [{"type": "text", "text": m["content"]}] + [
                    {"type": "image", "source": {"type": "base64", "media_type": i["media_type"], "data": i["data"]}}
                    for i in m.get("images") or []])
            elif role == "assistant":
                blocks = [{"type": "text", "text": m["content"]}] if m.get("content") else []
                blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                           for c in m.get("tool_calls") or []]
                if blocks:
                    push("assistant", blocks)
            elif role == "tool":
                content = [{"type": "text", "text": m["content"]}] + [
                    {"type": "image", "source": {"type": "base64", "media_type": i["media_type"], "data": i["data"]}}
                    for i in m.get("images") or []]
                push("user", [{"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": content}])
        return "\n\n".join(system_parts), out

    def _body(self, messages: list[dict]) -> dict:
        system, msgs = self._convert(messages)
        body = {"model": self.model, "max_tokens": int(self.cfg.get("max_tokens", DEFAULT_MAX_TOKENS)), "messages": msgs}
        if system:
            body["system"] = system
        if re.search(r"claude-(?:sonnet|opus)-(?:4-(?:6|7|8|9)|5(?:-|$))", self.model.lower()):
            mode = getattr(self, "thinking_mode", "medium")
            effort = {"off": "low", "low": "low", "medium": "medium", "high": "high",
                      "extra": "xhigh", "max": "max"}.get(mode, "medium")
            model = self.model.lower()
            if mode == "off" and "sonnet-5-5" in model:
                # Sonnet 5.5 rejects `disabled`; `between_tools` is its lowest-latency mode.
                body["thinking"] = {"type": "between_tools"}
            elif mode == "off" and "sonnet-5" in model:
                body["thinking"] = {"type": "disabled"}
            elif mode == "off" and re.search(r"claude-(?:sonnet|opus)-4-(?:6|7|8|9)", model):
                # On Claude 4.6-4.9, omitting `thinking` leaves reasoning disabled.
                return body
            else:
                # A readable summary, so people can follow the reasoning (the default returns no text).
                # Thinking blocks are not sent back on later steps: the system prompt carries live
                # canvas state and changes every step, which would invalidate them anyway.
                body["thinking"] = {"type": "adaptive", "display": "summarized"}
            body["output_config"] = {"effort": effort}
        return body

    async def chat_completion(self, messages, tools=None, on_progress=None) -> Completion:
        body = self._body(messages)
        if tools:
            body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                             for t in tools]
        hold = None
        if self.budget:
            try:
                body["max_tokens"], hold = self.budget.reserve(self.model, estimate_input_tokens(messages, tools),
                                                               body["max_tokens"])
            except BudgetExceeded as e:
                raise ProviderError(str(e)) from e
        text: list[str] = []
        thinking: list[str] = []
        calls: dict[int, dict] = {}
        usage: dict = {}
        stop_reason = None
        try:
            context = await begin_context(messages, tools, self.model, self.cfg.get("context_window"), self.vision)
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=5.0)) as client:
                async with client.stream("POST", API_URL, headers=self._headers(), json={**body, "stream": True}) as r:
                    if r.status_code >= 400:
                        raise ProviderError(f"HTTP {r.status_code}: {(await r.aread())[:200].decode(errors='replace')}")
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        event = json.loads(line[5:])
                        kind = event.get("type")
                        if kind == "message_start":
                            usage.update(event["message"].get("usage") or {})
                        elif kind == "content_block_start" and event["content_block"].get("type") == "tool_use":
                            block = event["content_block"]
                            calls[event["index"]] = {"id": block["id"], "name": block["name"], "args": ""}
                        elif kind == "content_block_delta":
                            delta = event["delta"]
                            if delta.get("type") == "text_delta":
                                text.append(delta["text"])
                                await stream_text(delta["text"])
                            elif delta.get("type") == "thinking_delta":
                                thinking.append(delta["thinking"])
                                await count_tokens(delta["thinking"], kind="thinking")
                            elif delta.get("type") == "input_json_delta" and event["index"] in calls:
                                calls[event["index"]]["args"] += delta["partial_json"]
                                await count_tokens(delta["partial_json"])
                        elif kind == "message_delta":
                            usage.update(event.get("usage") or {})
                            stop_reason = (event.get("delta") or {}).get("stop_reason", stop_reason)
                        elif kind == "error":
                            raise ProviderError(str((event.get("error") or {}).get("message", "stream error"))[:200])
        except httpx.ReadTimeout:
            raise ProviderError(f"Claude produced no output for {self.timeout:.0f}s")
        finally:
            if self.budget and usage:
                self.budget.record(self.model, usage)  # what was written so far is billed, even if it was cut off
            if hold:
                self.budget.release(hold)
        if stop_reason == "refusal":
            raise ProviderError("Claude declined this request")
        input_tokens = sum(usage.get(key, 0) or 0 for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        await finish_context(context, input_tokens if "input_tokens" in usage else None, usage.get("output_tokens"))
        tool_calls = [ToolCall(id=c["id"], name=c["name"], arguments=parse_arguments(c["args"] or "{}"))
                      for _, c in sorted(calls.items())]
        return Completion(content="".join(text), tool_calls=tool_calls, provider=self.name, model=self.model,
                          thinking="".join(thinking).strip())

    async def stream_chat(self, messages) -> AsyncIterator[str]:
        body = self._body(messages) | {"stream": True}
        async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=5.0)) as client:
            async with client.stream("POST", API_URL, headers=self._headers(), json=body) as r:
                if r.status_code >= 400:
                    raise ProviderError(f"HTTP {r.status_code}")
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    event = json.loads(line[5:])
                    if event.get("type") == "content_block_delta" and event["delta"].get("type") == "text_delta":
                        yield event["delta"]["text"]
