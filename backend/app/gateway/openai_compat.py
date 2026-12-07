"""Adapter for any OpenAI-compatible /chat/completions endpoint.

Covers OpenAI itself, Ollama (localhost:11434/v1), LM Studio (localhost:1234/v1), Gemini's
OpenAI-compatible endpoint, vLLM, OpenRouter, etc.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import AsyncIterator

import httpx

from .base import NO_VISION_NOTE, BaseModelProvider, Completion, ProviderError, ToolCall, count_tokens, parse_arguments, reply_stream, stream_text
from . import fit_context
from .context_usage import begin_context, finish_context


def api_reasoning_effort(base_url: str, model: str, mode: str) -> str | None:
    """Use reasoning controls only on API/model families that document this parameter."""
    url, model = base_url.lower(), model.lower()
    if "generativelanguage.googleapis.com" in url:
        if model.startswith("gemini-2.5"):
            if mode == "off":
                return None if "pro" in model else "none"
            return {"low": "low", "medium": "medium", "high": "high", "extra": "high", "max": "high"}.get(mode)
        if model.startswith(("gemini-3", "gemini-4")):
            # Gemini 3/4 thinking cannot be disabled. `low` is the common minimum;
            # `minimal` is unsupported on several current model variants.
            return {"off": "low", "low": "low", "medium": "medium", "high": "high",
                    "extra": "high", "max": "high"}.get(mode)
    if "api.openai.com" in url and model.startswith("gpt-5"):
        if mode == "off":
            return "none" if model.startswith("gpt-5.5") else None
        if mode in ("low", "medium", "high"):
            return mode
        return {"extra": "xhigh", "max": "max"}.get(mode) if model.startswith("gpt-5.5") else "high"
    return None


def skip_thinking(mode: str, messages: list[dict]) -> bool:
    """Off and Low don't think out loud. On Medium, nor does a short question: measured below, that's most of the wait."""
    if mode in ("off", "low"):
        return True
    if mode != "medium" or not messages or messages[-1].get("role") != "user":
        return False
    last = messages[-1].get("content")
    return isinstance(last, str) and len(last) <= 200 and "```" not in last


class OpenAICompatProvider(BaseModelProvider):
    can_stop_thinking = False  # our own llama.cpp takes the setting; other servers may refuse a request with it
    timings: dict | None = None

    def __init__(self, name: str, cfg: dict) -> None:
        super().__init__(name, cfg)
        self.base_url = cfg["base_url"].rstrip("/")
        self.kind = cfg.get("kind", "cloud")
        self.max_time = float(cfg.get("max_time", 900))  # hard cap per step; `timeout` is the idle limit

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def _client(self) -> httpx.AsyncClient:
        # Short connect timeout so a local server that isn't running fails fast and we fall back.
        return httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=3.0), trust_env=not self.can_stop_thinking)

    def _convert(self, messages: list[dict], prompted: bool = False) -> list[dict]:
        """prompted=True: the server ignores `tools`, so tool calls and results are written as plain
        text turns (the model was told the JSON format in the system prompt)."""
        out: list[dict] = []
        pending_images: list[dict] = []

        def flush_images() -> None:
            # Tool messages can't carry images in the OpenAI format, and nothing may sit between an
            # assistant's tool calls and their results, so screenshots follow as one user message.
            if pending_images:
                size = pending_images[-1]
                note = (f"Screenshot after your last action ({size['width']}x{size['height']} pixels, origin top-left):"
                        if "width" in size else "Screenshot after your last action:")
                out.append({"role": "user", "content": [{"type": "text", "text": note}] + [
                    {"type": "image_url", "image_url": {"url": f"data:{i['media_type']};base64,{i['data']}"}}
                    for i in pending_images]})
                pending_images.clear()

        for m in messages:
            if m["role"] != "tool":
                flush_images()
            if prompted and m["role"] == "assistant" and m.get("tool_calls"):
                calls = [{"name": c.name, "arguments": c.arguments} for c in m["tool_calls"]]
                out.append({"role": "assistant", "content": "\n".join(json.dumps(c) for c in calls)})
            elif prompted and m["role"] == "tool":
                out.append({"role": "user", "content": f"Result of {m.get('name', 'tool')}: {m['content']}"})
                if m.get("images"):
                    if self.vision:
                        pending_images.extend(m["images"])
                    else:
                        out[-1]["content"] += " " + NO_VISION_NOTE
            elif m["role"] == "assistant" and m.get("tool_calls"):
                out.append({
                    "role": "assistant",
                    "content": m.get("content") or None,
                    "tool_calls": [{"id": c.id, "type": "function",
                                    "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                                   for c in m["tool_calls"]],
                })
            elif m["role"] == "tool":
                content = m["content"]
                if m.get("images"):
                    if self.vision:
                        pending_images.extend(m["images"])
                    else:
                        content += " " + NO_VISION_NOTE
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": content})
            elif m["role"] == "user" and m.get("images") and self.vision:
                out.append({"role": "user", "content": [{"type": "text", "text": m["content"]}] + [
                    {"type": "image_url", "image_url": {"url": f"data:{i['media_type']};base64,{i['data']}"}}
                    for i in m["images"]]})
            else:
                out.append({"role": m["role"], "content": m["content"]})
        flush_images()
        return out

    async def chat_completion(self, messages, tools=None, on_progress=None) -> Completion:
        """Streams the reply, so `timeout` means "no output for that long" rather than "finished
        within that long" — a slow local model that is still writing never gets cut off."""
        stream = reply_stream.get()
        assistant_prefix = getattr(stream, "assistant_prefix", "") if self.can_stop_thinking else ""
        if assistant_prefix:
            messages = [*messages, {"role": "assistant", "content": assistant_prefix}]
        prompted = bool(tools) and not self.native_tools
        window = getattr(self, "context_limit", None) or self.cfg.get("context_window")
        window = window if type(window) is int and window > 0 else None
        planned_output = getattr(stream, "max_output_tokens", None) if self.can_stop_thinking else None

        def budget_for(scale: float = 1.0) -> int:
            """Tokens the messages may use: the window less room to answer and the tool list."""
            reserve = min(8192, max(128, window // 2)) if planned_output is not None else min(2048, window // 4)
            if planned_output is not None:
                reserve = min(reserve, planned_output)
            return int((window - reserve - fit_context.tools_tokens(tools) - 64) * scale)

        def build(msgs: list[dict]) -> list[dict]:
            out = self._convert(msgs, prompted=prompted)
            return _with_prompted_tools(out, tools) if prompted else out

        if window:
            messages, _ = fit_context.fit(messages, budget_for())
        converted = build(messages)
        body: dict = {"model": self.model, "messages": converted, "stream": True}
        if effort := api_reasoning_effort(self.base_url, self.model, getattr(self, "thinking_mode", "medium")):
            body["reasoning_effort"] = effort
        mode = getattr(self, "thinking_mode", "medium")
        if self.can_stop_thinking and (assistant_prefix or mode == "off" or getattr(stream, "reasoning_budget", None) == 0 or (
            not getattr(self, "planned_thinking", False) and skip_thinking(mode, messages)
        )):
            # A model that can think does so at length unless told not to, off or not. Measured on Bonsai 27B for one short
            # summary: 218 seconds and 2,500 tokens that never reached an answer, against 8 seconds and 85 tokens.
            body["chat_template_kwargs"] = {"enable_thinking": False}
        if tools and not prompted:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        limit = getattr(stream, "max_output_tokens", None) if self.can_stop_thinking else None
        if self.can_stop_thinking:  # built-in llama.cpp supports streamed usage
            body["stream_options"] = {"include_usage": True}
            for key, value in (getattr(self, "sampling", None) or {}).items():
                body.setdefault(key, value)
            body.setdefault("repeat_penalty", 1.03)
            body.setdefault("repeat_last_n", 64)
            if schema := getattr(stream, "response_schema", None):
                body["response_format"] = {"type": "json_schema", "json_schema": {"name": "line_edits", "schema": schema}}
            if (reasoning_budget := getattr(stream, "reasoning_budget", None)) is not None:
                body["reasoning_budget_tokens"] = reasoning_budget
            if limit is not None:
                context_limit = getattr(self, "context_limit", None) or 8192
                body["max_tokens"] = min(limit, max(128, min(8192, context_limit // 2)))
        context = await begin_context(messages, tools, getattr(self, "context_model", self.model),
                                      getattr(self, "context_limit", self.cfg.get("context_window")), self.vision)

        text: list[str] = []
        thinking: list[str] = []
        partial: dict[int, dict] = {}  # streamed tool calls, assembled by index
        scale = 1.0
        for attempt in range(3):
            try:
                await self._send(body, text, thinking, partial, ended := {}, on_progress)
                usage, finish_reason, finished = ended["usage"], ended["finish_reason"], ended["finished"]
                break
            except ProviderError as error:
                numbers = fit_context.overflow_numbers(str(error))
                streamed = any(text) or any(thinking) or partial  # never resend once part of a reply has been shown
                if not window or numbers is None or streamed or attempt == 2:
                    raise
                prompt, ctx = numbers
                # The model counted more than we estimated: shrink by its own numbers, plus a margin.
                scale *= min(0.9, (ctx / prompt) * 0.9) if prompt and ctx else 0.75
                messages, _ = fit_context.fit(messages, budget_for(scale))
                body["messages"] = build(messages)

        await finish_context(context, usage.get("prompt_tokens"), usage.get("completion_tokens"))
        if not (finish_reason or finished):
            raise ProviderError("the model stream ended before it signaled completion")
        calls = [ToolCall(id=s["id"] or f"call_{uuid.uuid4().hex[:8]}", name=s["name"],
                          arguments=parse_arguments(s["args"] or "{}"))
                 for _, s in sorted(partial.items()) if s["name"]]
        content, reasoning = split_think_tags("".join(text))
        if not calls and tools:
            calls = calls_from_text(content, {t["name"] for t in tools})
            if calls:
                content = ""
        return Completion(content=content, tool_calls=calls, provider=self.name, model=self.model,
                          thinking=("".join(thinking) + reasoning).strip(), finish_reason=finish_reason)

    async def _send(self, body: dict, text: list, thinking: list, partial: dict, out: dict, on_progress) -> None:
        """One streamed request. Fills text/thinking/partial as it goes and out with usage and how it ended."""
        usage: dict = {}
        finish_reason = ""
        finished = False
        last_report = time.monotonic()
        try:
            async with self._client() as client:
                async with client.stream("POST", f"{self.base_url}/chat/completions",
                                         headers=self._headers(), json=body) as r:
                    if r.status_code >= 400:
                        raise ProviderError(f"HTTP {r.status_code}: {(await r.aread())[:300].decode(errors='replace')}")
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            finished = True
                            break
                        chunk = json.loads(data)
                        if chunk.get("error"):  # a server can start a reply fine and fail partway
                            problem = chunk["error"]
                            raise ProviderError(str(problem.get("message") if isinstance(problem, dict) else problem)[:300])
                        if chunk.get("timings"):  # llama.cpp's own speed numbers, on its last chunk
                            self.timings = chunk["timings"]
                        if chunk.get("usage"):
                            usage = chunk["usage"]
                        choice = (chunk.get("choices") or [{}])[0]
                        finish_reason = choice.get("finish_reason") or finish_reason
                        delta = choice.get("delta") or {}
                        text.append(delta.get("content") or "")
                        await stream_text(delta.get("content") or "")
                        thinking.append(delta.get("reasoning_content") or delta.get("reasoning") or "")
                        await count_tokens(delta.get("reasoning_content") or delta.get("reasoning") or "", kind="thinking")
                        for tc in delta.get("tool_calls") or []:
                            slot = partial.setdefault(tc.get("index", 0), {"id": None, "name": "", "args": ""})
                            slot["id"] = tc.get("id") or slot["id"]
                            fn = tc.get("function") or {}
                            slot["name"] += fn.get("name") or ""
                            args = fn.get("arguments")
                            piece = json.dumps(args) if isinstance(args, dict) else (args or "")
                            slot["args"] += piece
                            await count_tokens(piece)
                        if on_progress and time.monotonic() - last_report > 1.5:
                            last_report = time.monotonic()
                            await on_progress("".join(thinking) + "".join(text), sum(map(len, text + thinking)))
        except httpx.ReadTimeout:
            raise ProviderError(f"the model produced no output for {self.timeout:.0f}s")
        except httpx.RequestError as error:
            raise ProviderError(f"the connection to the model was interrupted ({type(error).__name__})") from error
        out.update(usage=usage, finish_reason=finish_reason, finished=finished)

    async def stream_chat(self, messages) -> AsyncIterator[str]:
        body = {"model": self.model, "messages": self._convert(messages), "stream": True}
        async with self._client() as client:
            async with client.stream("POST", f"{self.base_url}/chat/completions",
                                     headers=self._headers(), json=body) as r:
                if r.status_code >= 400:
                    raise ProviderError(f"HTTP {r.status_code}")
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    choices = json.loads(data).get("choices") or [{}]
                    delta = choices[0].get("delta", {}).get("content")
                    if delta:
                        yield delta


def split_think_tags(text: str) -> tuple[str, str]:
    """Many local models write their reasoning inline as <think>…</think>: (reply, reasoning)."""
    reasoning = "\n".join(m.strip() for m in re.findall(r"<think>(.*?)</think>", text, re.S))
    visible = re.sub(r"<think>.*?</think>\s*", "", text, flags=re.S)
    if visible.lstrip().startswith("<think>"):
        # The model can hit its output limit before it closes its opening reasoning tag.
        return "", "\n".join(filter(None, (reasoning, visible.lstrip()[len("<think>"):].strip())))
    return visible, reasoning


def _with_prompted_tools(messages: list[dict], tools: list[dict]) -> list[dict]:
    """For models whose server drops `tools`: describe the tools in the system prompt and ask for
    JSON tool calls in the reply text, which calls_from_text then recovers."""
    listing = "\n".join(f"- {t['name']}: {t['description']}\n  parameters: {json.dumps(t['parameters'])}"
                        for t in tools)
    block = ("\n\n# Tools\nYou can call these tools:\n" + listing +
             "\n\nTo call a tool, reply with ONLY a JSON object on its own line (no explanation, or at "
             "most one short sentence before it — long reasoning makes you slow), e.g.\n"
             '{"name": "computer", "arguments": {"action": "screenshot"}}\n'
             "One call per line; nothing else in that reply. You will then get the result. Never claim "
             "you did something unless you called the tool and saw its result. When finished, reply in "
             "plain text with no JSON.")
    out = [dict(m) for m in messages]
    if out and out[0]["role"] == "system":
        out[0]["content"] += block
    else:
        out.insert(0, {"role": "system", "content": block.strip()})
    return out


def calls_from_text(content: str, tool_names: set[str]) -> list[ToolCall]:
    """Many local models (Qwen2.5-Coder, some Llama/Mistral builds) write tool calls as JSON in the
    message text instead of the tool_calls field, wrapped in whatever they like: code fences,
    <tool_call> or <tools> tags, a list, or several objects back to back. Recover every JSON value
    in the text that names a known tool and ignore everything around it."""
    calls: list[ToolCall] = []
    for data in _json_values(content):
        for item in data if isinstance(data, list) else [data]:
            if not isinstance(item, dict) or item.get("name") not in tool_names:
                continue
            args = item.get("arguments", item.get("parameters", {}))
            calls.append(ToolCall(id=f"call_{uuid.uuid4().hex[:8]}", name=item["name"],
                                  arguments=parse_arguments(args)))
    return calls


def _json_values(text: str):
    """Yield every top-level JSON object or array embedded anywhere in free text."""
    decoder = json.JSONDecoder()
    pos = 0
    while (start := _next_bracket(text, pos)) != -1:
        try:
            value, pos = decoder.raw_decode(text, start)
            yield value
        except json.JSONDecodeError:
            pos = start + 1


def _next_bracket(text: str, pos: int) -> int:
    hits = [i for i in (text.find("{", pos), text.find("[", pos)) if i != -1]
    return min(hits) if hits else -1
